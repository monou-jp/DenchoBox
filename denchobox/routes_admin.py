"""管理者向け画面（日常画面からは分離。メニュー「管理」からのみ入る）。"""
import datetime as dt
import json
import os
import csv
import zipfile

from bottle import abort, request, response

from . import archive, audit, backup, config, vault, database as s, retention, security, services
from .models import History, OpLog, PurgeRequest, Record, Session, User
from .services import ServiceError
from .web import download_zip
from .web import app, current_user, flash, go, jenv, log, login_required, render

ADMIN = ("admin",)


@app.route("/admin")
@login_required(*ADMIN)
def admin_home():
    return render("admin/index.html", status=compliance_status(),
                  pending=PurgeRequest.select().where(PurgeRequest.state == "pending").count(),
                  candidates=services.purge_candidates().count())


def compliance_status():
    """要件ごとの「いまの設定で満たせているか」の簡易表示。"""
    items = []
    items.append(("保存時の暗号化", vault.enabled(),
                  "SQLCipher・原本・バックアップの暗号化が有効" if vault.enabled() else "アプリによる暗号化は無効です"))
    items.append(("監査ログの外部保管", *archive.status()))
    no_edit = s.get_bool("no_edit_mode")
    items.append(("真実性：訂正削除の履歴", True,
                  "訂正削除できない方式（設定で有効）" if no_edit else "訂正削除の履歴が残る方式（標準・常時有効）"))
    n, probs, _ = audit.verify_history()
    items.append(("真実性：履歴の改ざん検知", not probs, f"ハッシュチェーン {n} 件。{'異常あり' if probs else '異常なし'}（詳細は整合性チェック）"))
    items.append(("可視性：検索（日付・金額・取引先／範囲／組合せ）", True, "標準機能（設定不要）"))
    items.append(("可視性：ダウンロードの求めへの対応", True, "検索結果のZIP一括出力／管理＞一括出力"))
    no_partner = Record.select().where((Record.status == "active") & ((Record.partner_name == "") | Record.amount.is_null() | Record.txn_date.is_null())).count()
    items.append(("検索項目の入力漏れ", no_partner == 0, f"確定済みで日付・金額・取引先が欠けているデータ {no_partner} 件"))
    drafts = Record.select().where(Record.status == "draft").count()
    items.append(("未確定のデータ", drafts == 0, f"{drafts} 件（取引情報の確定待ち。原本は保存済み）"))
    admins = list(User.select().where((User.role == "admin") & (User.active == True)))  # noqa: E712
    items.append(("管理者の2要素認証", all(u.totp_enabled for u in admins),
                  f"{sum(u.totp_enabled for u in admins)}/{len(admins)} 人が設定済み"))
    items.append(("事業者情報", bool(s.get("business_name")), s.get("business_name") or "未設定"))
    return items


# ---- ユーザー --------------------------------------------------------------
@app.route("/admin/users", method=["GET", "POST"])
@login_required(*ADMIN)
def admin_users():
    me = current_user()
    if request.method == "POST":
        if config.DEMO_MODE:
            abort(403, "デモではユーザーを変更できません")
        f = request.forms
        uid = f.get("id")
        try:
            if uid:
                u = User.get_or_none(User.id == int(uid))
                if not u:
                    abort(404)
                if f.get("action") == "reset_2fa":
                    if u.id == me.id and (config.PRODUCTION or s.get_bool("require_2fa_admin")):
                        abort(403, "管理者の2要素認証は必須です")
                    u.totp_secret, u.totp_enabled = "", False
                    u.save()
                    Session.delete().where(Session.user == u).execute()
                    log("user.reset_2fa", u.login)
                    flash(f"{u.name} の2要素認証を解除しました", "warning")
                    go("/admin/users")
                old = (u.role, u.active)
                u.name = f.getunicode("name", u.name).strip() or u.name
                u.email = f.getunicode("email", "").strip()
                new_role = f.get("role", u.role)
                if new_role not in User.ROLES:
                    raise ValueError("権限を選んでください")
                new_active = f.get("active") == "1"
                if u.id == me.id and (new_role != "admin" or not new_active):
                    raise ValueError("自分自身の管理者権限は外せません")
                u.role, u.active = new_role, new_active
                if f.getunicode("password"):
                    p = security.password_problem(f.getunicode("password"))
                    if p:
                        raise ValueError(p)
                    u.password_hash = security.hash_password(f.getunicode("password"))
                    Session.delete().where(Session.user == u).execute()
                if old != (u.role, u.active):
                    Session.delete().where(Session.user == u).execute()
                u.locked_until = None
                u.save()
                log("user.update", u.login, f"password_changed={bool(f.get('password'))} role {old[0]}→{u.role} active {old[1]}→{u.active}")
            else:
                login = f.getunicode("login", "").strip()
                if not login:
                    raise ValueError("ログインIDを入力してください")
                if User.select().where(User.login == login).exists():
                    raise ValueError("このログインIDは使われています")
                p = security.password_problem(f.getunicode("password", ""))
                if p:
                    raise ValueError(p)
                if f.get("role") not in User.ROLES:
                    raise ValueError("権限を選んでください")
                u = User.create(login=login, name=f.getunicode("name", "").strip() or login,
                                email=f.getunicode("email", "").strip(), role=f.get("role"),
                                password_hash=security.hash_password(f.getunicode("password")))
                log("user.create", u.login, u.role)
            flash("保存しました")
        except ValueError as e:
            flash(str(e), "danger")
        go("/admin/users")
    return render("admin/users.html", users=User.select().order_by(User.id))


# ---- 設定 ------------------------------------------------------------------
SETTING_KEYS = ["business_name", "representative", "entity_type", "fiscal_year_end_month", "retention_years",
                "no_edit_mode", "correction_reasons", "doc_types", "require_2fa_admin", "session_minutes",
                "allowed_ext", "sales_under_50m"]
BOOL_KEYS = {"no_edit_mode", "require_2fa_admin", "sales_under_50m"}


@app.route("/admin/settings", method=["GET", "POST"])
@login_required(*ADMIN)
def admin_settings():
    if request.method == "POST":
        values = {k: ("1" if request.forms.get(k) else "0") if k in BOOL_KEYS
                  else request.forms.getunicode(k, s.get(k)) for k in SETTING_KEYS}
        if config.PRODUCTION:
            values["require_2fa_admin"] = "1"
        for key, lo, hi in (("retention_years", 5, 30), ("fiscal_year_end_month", 1, 12),
                            ("session_minutes", 10, 1440)):
            if values[key] not in {str(i) for i in range(lo, hi + 1)}:
                abort(400, "保存年数・決算月・セッション時間を確認してください")
        if values["entity_type"] not in ("individual", "corporation") or not values["allowed_ext"].strip():
            abort(400)
        if config.DEMO_MODE:
            abort(403, "デモでは設定を変更できません")
        changes = []
        for k, new in values.items():
            old = s.get(k)
            if new != old:
                s.put(k, new)
                changes.append(f"{k}: {old!r} → {new!r}")
        if changes:
            log("settings.update", detail="\n".join(changes))
            if any(c.startswith(("retention_years", "entity_type", "fiscal_year_end_month")) for c in changes):
                n = recalc_retention(current_user())
                flash(f"保存期限を再計算しました（{n} 件。延長のみ・短縮はしません）", "info")
        flash("設定を保存しました")
        go("/admin/settings")
    return render("admin/settings.html", production=config.PRODUCTION)


def recalc_retention(user):
    """保存期限を再計算する。安全のため「延びる」場合だけ反映し、履歴に残す。"""
    n = 0
    for r in Record.select().where(Record.status.in_(["active", "cancelled", "draft"]) & Record.txn_date.is_null(False)):
        new = retention.retention_until(r.txn_date)
        if new and (r.retention_until is None or new > r.retention_until):
            before = services.full_snapshot(r)
            r.retention_until = new
            r.save()
            audit.add_history(r, "update", before, services.full_snapshot(r), reason="保存期間設定の変更による保存期限の延長", actor=user)
            n += 1
    return n


# ---- 操作ログ・履歴 ---------------------------------------------------------
@app.route("/admin/logs")
@login_required(*ADMIN)
def admin_logs():
    q = OpLog.select().order_by(OpLog.seq.desc())
    f = {k: request.query.getunicode(k, "") for k in ("user", "action", "date_from", "date_to")}
    if f["user"]:
        q = q.where(OpLog.user_name.contains(f["user"]))
    if f["action"]:
        q = q.where(OpLog.action.startswith(f["action"]))
    if f["date_from"]:
        q = q.where(OpLog.at >= f["date_from"])
    if f["date_to"]:
        try:
            q = q.where(OpLog.at < (dt.date.fromisoformat(f["date_to"]) + dt.timedelta(days=1)).isoformat())
        except (ValueError, OverflowError):
            abort(400)
    page = min(1000000, max(1, request.query.get("page", 1, type=int)))
    total = q.count()
    if request.query.get("format") == "csv":
        import csv, io
        buf = io.StringIO()
        buf.write("﻿")
        w = csv.writer(buf)
        w.writerow(["連番", "日時", "ユーザー", "IP", "操作", "対象", "詳細", "ハッシュ"])
        for r in q.order_by(OpLog.seq):
            services.csv_row(w, [r.seq, r.at, r.user_name, r.ip, r.action, r.target, r.detail, r.hash])
        log("export.oplog")
        response.content_type = "text/csv; charset=utf-8"
        response.set_header("Content-Disposition", "attachment; filename=oplog.csv")
        return buf.getvalue()
    return render("admin/logs.html", rows=q.paginate(page, 100), total=total, page=page,
                  pages=(total + 99) // 100, f=f)


@app.route("/admin/history")
@login_required("admin", "viewer")
def admin_history():
    q = History.select().where(History.action.not_in(["draft_update"])).order_by(History.seq.desc())
    if request.query.get("all"):
        q = History.select().order_by(History.seq.desc())
    if request.query.get("changes_only", "1") == "1" and not request.query.get("all"):
        q = q.where(History.action.in_(["update", "file_replace", "cancel", "restore", "purge"]))
    page = min(1000000, max(1, request.query.get("page", 1, type=int)))
    if not current_user().can_edit:
        q = q.where(History.record_id.in_(Record.select(Record.id).where(Record.confirmed_at.is_null(False))))
    total = q.count()
    log("history.list")
    return render("admin/history.html", rows=q.paginate(page, 100), total=total, page=page, pages=(total + 99) // 100)


# ---- 整合性チェック ---------------------------------------------------------
@app.route("/admin/integrity", method=["GET", "POST"])
@login_required(*ADMIN)
def admin_integrity():
    report = None
    if request.method == "POST":
        report = services.verify_integrity(check_files=True)
        log("integrity.check", detail=("OK" if report["ok"] else "NG") + f" history_tail={report['history_tail']}")
    return render("admin/integrity.html", report=report)


# ---- 一括出力・取り込み -----------------------------------------------------
@app.route("/admin/export")
@login_required(*ADMIN)
def admin_export():
    years = sorted({r.txn_date.year for r in Record.select(Record.txn_date).where(Record.txn_date.is_null(False))}, reverse=True)
    return render("admin/export.html", years=years)


@app.route("/admin/import", method=["GET", "POST"])
@login_required(*ADMIN)
def admin_import():
    result = None
    if request.method == "POST":
        if request.forms.get("electronic") != "1":
            flash("電子で授受したデータであることの確認が必要です", "danger")
            go("/admin/import")
        up = request.files.get("file")
        if not up:
            abort(400)
        try:
            result = services.import_zip(up.file, current_user())
            log("import.zip", detail=f"ok={result['ok']} errors={len(result['errors'])}")
        except (ServiceError, ValueError, csv.Error, zipfile.BadZipFile):
            log("import.failed")
            flash("ZIP または index.csv の形式やサイズを確認してください", "danger")
    return render("admin/import.html", result=result)


@app.route("/admin/backup", method=["GET", "POST"])
@login_required(*ADMIN)
def admin_backup():
    if request.method == "POST":
        if config.DEMO_MODE:
            abort(403, "デモではバックアップのダウンロードはできません")
        if not request.environ.get("dbx.reauthenticated") and not security.check_password(request.forms.getunicode("password", ""), current_user().password_hash):
            log("backup.denied")
            abort(403, "パスワードが違います")
        try:
            path = backup.create_backup()
        except (OSError, ValueError):
            log("backup.failed")
            abort(409, "バックアップに失敗しました。整合性と空き容量を確認してください")
        try:
            log("backup.download", os.path.basename(path))
        except Exception:
            os.remove(path)
            raise
        return download_zip(path, os.path.basename(path))
    return render("admin/backup.html", encrypted=vault.enabled())


# ---- 保存期間・廃棄 ---------------------------------------------------------
@app.route("/admin/retention", method=["GET", "POST"])
@login_required(*ADMIN)
def admin_retention():
    me = current_user()
    if request.method == "POST":
        if config.DEMO_MODE:
            abort(403, "デモでは廃棄はできません")
        act = request.forms.get("action")
        try:
            if act == "request":
                rec = Record.get_or_none(Record.id == request.forms.get("record_id", 0, type=int))
                if not rec:
                    abort(404)
                services.request_purge(rec, me, request.forms.getunicode("reason", ""))
                log("purge.request", rec.record_no)
                flash(f"{rec.record_no} の廃棄を申請しました")
            elif act == "approve":
                if not request.environ.get("dbx.reauthenticated") and not security.check_password(request.forms.getunicode("password", ""), me.password_hash):
                    log("purge.denied")
                    raise ServiceError("パスワードが違います（承認には再入力が必要です）")
                req = PurgeRequest.get_or_none(PurgeRequest.id == request.forms.get("req_id", 0, type=int))
                if not req:
                    abort(404)
                services.approve_purge(req, me)
                log("purge.approve", req.record.record_no)
                flash(f"{req.record.record_no} の原本を廃棄しました。廃棄の記録は履歴に残ります。", "warning")
            elif act == "reject":
                req = PurgeRequest.get_or_none(PurgeRequest.id == request.forms.get("req_id", 0, type=int))
                if not req:
                    abort(404)
                if not PurgeRequest.update(state="rejected").where(PurgeRequest.id == req.id, PurgeRequest.state == "pending").execute():
                    raise ServiceError("承認待ちの申請ではありません")
                log("purge.reject", req.record.record_no)
        except ServiceError as e:
            flash(str(e), "danger")
        go("/admin/retention")
    return render("admin/retention.html", candidates=services.purge_candidates().limit(500),
                  reqs=PurgeRequest.select().order_by(PurgeRequest.id.desc()).limit(100))


# ---- 事務処理規程・システム概要書 -------------------------------------------
DOC_TEMPLATES = {"regulation": ("事務処理規程", "docs/regulation.txt"),
                 "overview": ("システム概要書", "docs/system_overview.txt")}


@app.route("/admin/documents/<kind>")
@login_required(*ADMIN)
def admin_documents(kind):
    if kind not in DOC_TEMPLATES:
        abort(404)
    title, tpl = DOC_TEMPLATES[kind]
    p = request.query
    ctx = {"business_name": p.getunicode("business_name") or s.get("business_name") or "＿＿＿＿＿＿",
           "representative": p.getunicode("representative") or s.get("representative") or "＿＿＿＿＿＿",
           "manager": p.getunicode("manager") or s.get("representative") or "＿＿＿＿＿＿",
           "start_date": p.getunicode("start_date") or dt.date.today().isoformat(),
           "is_individual": s.get("entity_type") != "corporation",
           "retention_years": s.get("retention_years"),
           "no_edit_mode": s.get_bool("no_edit_mode")}
    text = jenv.get_template(tpl).render(**ctx)
    log("document.output", kind)
    if p.get("download"):
        response.content_type = "text/plain; charset=utf-8"
        from urllib.parse import quote
        response.set_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(title)}.txt")
        return "﻿" + text
    return render("admin/document.html", title=title, kind=kind, text=text, ctx=ctx)
