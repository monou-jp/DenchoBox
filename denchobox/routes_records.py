"""日常の画面：入れる（登録）・探す（検索）・見る（閲覧）。"""
import csv
import datetime as dt
import io
import os

from bottle import abort, request, response, static_file

from . import config, database as s, hooks, services, storage
from .models import FileVersion, History, MonthlyCheck, Partner, Record
from .services import ServiceError
from .web import download_zip
from .web import (PKG_DIR, app, current_user, flash, go, log, login_required, render)

EDITORS = ("admin", "user")


def get_record(rid) -> Record:
    rec = Record.get_or_none(Record.id == int(rid))
    if not rec:
        abort(404, "データが見つかりません")
    user = current_user()
    if rec.status in ("cancelled", "purged") and not (user.can_audit or user.can_edit):
        abort(404)
    if not rec.confirmed_at and not user.can_edit:
        abort(404)
    if request.method == "POST" and request.forms.get("_revision") != revision(rec):
        request.environ["dbx.conflict"] = rec.record_no
        abort(409, "別の操作で更新されました。再読み込みして変更内容を確認してください。")
    return rec


def revision(rec):
    entry = History.select(History.seq).where(History.record_id == rec.id).order_by(History.seq.desc()).first()
    return str(entry.seq) if entry else ""


def change_reason():
    selected = request.forms.getunicode("reason", "").strip()
    if selected == "__other":
        return request.forms.getunicode("reason_other", "").strip()
    return selected


def form_data():
    f = request.forms
    return {k: f.getunicode(k, "") for k in ("txn_date", "amount", "partner_name", "doc_type", "direction",
                                              "invoice_no", "doc_number", "memo") if k in f}


@app.route("/static/<path:path>")
def static(path):
    resp = static_file(path, root=str(PKG_DIR / "static"))
    resp.set_header("Cache-Control", "public, max-age=86400")
    return resp


# ---- ホーム（入れる） --------------------------------------------------------
@app.route("/")
@login_required()
def home():
    user = current_user()
    if user.role == "viewer":
        go("/search")
    recent = (Record.select().where(Record.status.in_(["active", "draft"]))
              .order_by(Record.id.desc()).limit(8))
    last_month = (dt.date.today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    return render("home.html", recent=recent, stats=services.stats(),
                  last_check=MonthlyCheck.select().order_by(MonthlyCheck.ym.desc()).first(),
                  last_month=last_month)


@app.route("/upload", method="POST")
@login_required(*EDITORS)
def upload():
    user = current_user()
    confirmed = request.forms.get("electronic") == "1"
    files = request.files.getall("files")
    if not files:
        flash("ファイルを選んでください", "warning")
        go("/")
    ok, errors, last = 0, [], None
    for up in files:
        name = up.raw_filename or up.filename
        try:
            last = services.upload(up.file, name, user, confirmed)
            ok += 1
            log("record.upload", last.record_no, name)
        except (ServiceError, ValueError) as e:
            errors.append(f"{name}: {e}")
    for e in errors:
        flash(e, "danger")
    if ok:
        flash(f"{ok} 件の原本を保存しました。取引情報を確認して「確定」してください。")
        if ok == 1:
            go(f"/records/{last.id}")
        go("/inbox")
    go("/")


@app.route("/inbox")
@login_required(*EDITORS)
def inbox():
    drafts = Record.select().where(Record.status == "draft").order_by(Record.id)
    return render("inbox.html", drafts=drafts)


# ---- 見る --------------------------------------------------------------------
@app.route("/records/<rid:int>")
@login_required()
def record_view(rid):
    rec = get_record(rid)
    user = current_user()
    version = revision(rec)
    log("record.view", rec.record_no)
    current = rec.current_file()
    try:
        data = storage.verified_bytes(current) if current and not current.purged else None
    except (OSError, ValueError):
        log("file.integrity_failed", rec.record_no)
        abort(409, "原本の整合性を確認してください")
    sugg = services.suggestions(rec, data) if data and rec.status == "draft" and user.can_edit else {}
    preview = None
    f = current
    if f and not f.purged and (f.mime in ("text/csv", "text/plain", "text/tab-separated-values")
                               or f.original_name.lower().endswith((".csv", ".tsv", ".txt"))):
        preview = csv_preview(f, data)
    editable = user.can_edit and rec.status != "purged" and not (rec.status != "draft" and s.get_bool("no_edit_mode"))
    return render("record.html", rec=rec, revision=version, sugg=sugg, preview=preview, editable=editable,
                  partners=[p.name for p in Partner.select().where(Partner.active == True).order_by(Partner.kana, Partner.name)],  # noqa: E712
                  reasons=s.get_lines("correction_reasons"), doc_types=s.get_lines("doc_types"),
                  history_count=History.select().where(History.record_id == rec.id).count(),
                  invoice_ok=services.invoice_no_valid(rec.invoice_no) if rec.invoice_no else None,
                  invoice_check=hooks.first("check_invoice_no", rec.invoice_no) if rec.invoice_no else None)


def csv_preview(f, data, limit=200):
    raw = data[:512 * 1024]
    for enc in ("utf-8-sig", "cp932"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        return None
    delim = "\t" if f.original_name.lower().endswith(".tsv") else ","
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))[:limit]
    except csv.Error:
        return None
    return {"rows": rows, "encoding": enc}


@app.route("/records/<rid:int>/save", method="POST")
@login_required(*EDITORS)
def record_save(rid):
    rec = get_record(rid)
    user = current_user()
    action = request.forms.get("action", "save")
    data = form_data()
    try:
        if rec.status == "draft" and action == "confirm":
            services.confirm(rec, data, user)
            log("record.confirm", rec.record_no)
            flash(f"{rec.record_no} を確定しました")
            nxt = Record.select().where((Record.status == "draft") & (Record.id != rec.id)).order_by(Record.id).first()
            if nxt and request.forms.get("next_draft"):
                go(f"/records/{nxt.id}")
            go(f"/records/{rec.id}")
        elif rec.status == "draft":
            services.save_draft(rec, data, user)
            log("record.draft_update", rec.record_no)
            flash("入力内容を一時保存しました（まだ未確定です）", "info")
        else:
            reason = change_reason()
            services.update(rec, data, user, reason)
            log("record.update", rec.record_no, reason)
            flash("訂正を保存しました。訂正前の内容は履歴に残っています。")
    except ServiceError as e:
        flash(str(e), "danger")
    go(f"/records/{rec.id}")


@app.route("/records/<rid:int>/replace", method="POST")
@login_required(*EDITORS)
def record_replace(rid):
    rec = get_record(rid)
    up = request.files.get("file")
    if not up:
        flash("ファイルを選んでください", "warning")
        go(f"/records/{rid}")
    reason = change_reason()
    try:
        fv = services.replace_file(rec, up.file, up.raw_filename or up.filename, current_user(), reason)
        log("record.file_replace", rec.record_no, f"v{fv.version}")
        flash(f"新しい版（版{fv.version}）として追加しました。以前の版もそのまま保存されています。")
    except (ServiceError, ValueError) as e:
        flash(str(e), "danger")
    go(f"/records/{rid}")


@app.route("/records/<rid:int>/cancel", method="POST")
@login_required(*EDITORS)
def record_cancel(rid):
    rec = get_record(rid)
    reason = change_reason()
    try:
        services.cancel(rec, current_user(), reason)
        log("record.cancel", rec.record_no, reason)
        flash("取り消しました。誤りだった場合は、この画面の「取り消しを元に戻す」で戻せます。", "warning")
    except ServiceError as e:
        flash(str(e), "danger")
    go(f"/records/{rid}")


@app.route("/records/<rid:int>/restore", method="POST")
@login_required(*EDITORS)
def record_restore(rid):
    rec = get_record(rid)
    try:
        services.restore(rec, current_user())
        log("record.restore", rec.record_no)
        flash("取り消しを元に戻しました")
    except ServiceError as e:
        flash(str(e), "danger")
    go(f"/records/{rid}")


@app.route("/records/<rid:int>/file/<ver:int>")
@login_required()
def record_file(rid, ver):
    rec = get_record(rid)
    fv = FileVersion.get_or_none((FileVersion.record == rec) & (FileVersion.version == ver))
    if not fv or fv.purged:
        abort(404, "ファイルがありません")
    inline = request.query.get("inline") == "1"
    try:
        data = storage.verified_bytes(fv)
    except (OSError, ValueError):
        log("file.integrity_failed", rec.record_no, f"v{ver}")
        abort(409, "原本の整合性を確認してください")
    safe_inline = fv.mime in ("application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp")
    disp = "inline" if inline and safe_inline else "attachment"
    log("file.view" if disp == "inline" else "file.download", rec.record_no, f"v{ver} {fv.original_name}")
    resp = response
    resp.content_type = fv.mime if safe_inline else "application/octet-stream"
    from urllib.parse import quote
    resp.set_header("Content-Disposition", f"{disp}; filename*=UTF-8''{quote(fv.original_name)}")
    resp.set_header("X-Content-Type-Options", "nosniff")
    if disp == "attachment":
        resp.set_header("Content-Security-Policy", "sandbox")
    resp.set_header("Cache-Control", "private, no-store")
    return data


@app.route("/records/<rid:int>/history")
@login_required("admin", "viewer")
def record_history(rid):
    rec = get_record(rid)
    log("history.view", rec.record_no)
    hist = History.select().where(History.record_id == rec.id).order_by(History.seq)
    return render("history.html", rec=rec, hist=hist)


@app.route("/records/<rid:int>/print")
@login_required()
def record_print(rid):
    rec = get_record(rid)
    log("record.print", rec.record_no)
    hist = History.select().where(History.record_id == rec.id).order_by(History.seq) if current_user().can_audit else []
    return render("record_print.html", rec=rec, hist=hist)


# ---- 探す --------------------------------------------------------------------
def search_params():
    keys = ("date_from", "date_to", "amount_from", "amount_to", "partner", "doc_type", "direction", "q", "status", "sort")
    return {k: request.query.getunicode(k, "") for k in keys}


def do_search(params):
    user = current_user()
    try:
        return services.search(params, include_cancelled=user.can_audit or user.can_edit,
                               include_drafts=user.can_edit)
    except ServiceError as exc:
        if request.path == "/search":
            raise
        abort(400, str(exc))


@app.route("/search")
@login_required()
def search():
    params = search_params()
    error = None
    results, total, page = [], 0, min(1000000, max(1, request.query.get("page", 1, type=int)))
    per = 50
    searched = any(params.values())
    try:
        q = do_search(params)
        total = q.count()
        totals = sum(r.amount or 0 for r in q)
        results = list(q.paginate(page, per))
    except ServiceError as e:
        error, totals = str(e), 0
    log("search", detail=",".join(k for k, v in params.items() if v))
    return render("search.html", params=params, results=results, total=total, totals=totals,
                  page=page, pages=(total + per - 1) // per, error=error, searched=searched,
                  doc_types=s.get_lines("doc_types"),
                  partners=[p.name for p in Partner.select().order_by(Partner.name)])


@app.route("/search/print")
@login_required()
def search_print():
    params = search_params()
    q = list(do_search(params))
    log("search.print", detail=",".join(k for k, v in params.items() if v))
    return render("search_print.html", params=params, results=q, totals=sum(r.amount or 0 for r in q))


@app.route("/search/export.csv")
@login_required()
def search_csv():
    params = search_params()
    q = list(do_search(params))
    log("export.csv", detail=f"{len(q)}件 " + ",".join(k for k, v in params.items() if v))
    response.content_type = "text/csv; charset=utf-8"
    response.set_header("Content-Disposition", f"attachment; filename=denchobox_{dt.date.today():%Y%m%d}.csv")
    return services.records_csv(q, include_hash=current_user().can_audit)


@app.route("/search/export.zip")
@login_required()
def search_zip():
    params = search_params()
    q = list(do_search(params))
    try:
        path = services.export_zip(q, include_history=current_user().can_audit)
    except ServiceError as exc:
        log("export.failed")
        abort(409, str(exc))
    try:
        log("export.zip", detail=f"{len(q)}件 " + ",".join(k for k, v in params.items() if v))
    except Exception:
        os.remove(path)
        raise
    return download_zip(path, f"denchobox_{dt.datetime.now():%Y%m%d_%H%M}.zip")


# ---- 取引先 ------------------------------------------------------------------
@app.route("/partners", method=["GET", "POST"])
@login_required(*EDITORS)
def partners():
    if request.method == "POST":
        f = request.forms
        pid = f.get("id")
        p = Partner.get_or_none(Partner.id == int(pid)) if pid else None
        name = f.getunicode("name", "").strip()
        if not name:
            flash("取引先名を入力してください", "warning")
            go("/partners")
        duplicate = Partner.get_or_none(Partner.name == name)
        if duplicate and (not p or duplicate.id != p.id):
            flash("同名の取引先が登録されています", "warning")
            go("/partners")
        if p is None:
            p = Partner(name=name)
        p.name, p.kana = name, f.getunicode("kana", "").strip()
        p.invoice_no = services.normalize_invoice_no(f.getunicode("invoice_no", ""))
        p.note = f.getunicode("note", "")
        p.active = f.get("active", "1") == "1"
        p.save()
        log("partner.save", p.name)
        flash("取引先を保存しました（過去の取引データの取引先名は変わりません）")
        go("/partners")
    items = Partner.select().order_by(Partner.kana, Partner.name)
    counts = {r.partner_name: r.c for r in Record.select(Record.partner_name, __import__("peewee").fn.COUNT(Record.id).alias("c"))
              .where(Record.status == "active").group_by(Record.partner_name)}
    return render("partners.html", items=items, counts=counts, valid=services.invoice_no_valid)


@app.route("/partners/import", method="POST")
@login_required(*EDITORS)
def partners_import():
    up = request.files.get("file")
    raw = up.file.read() if up else b""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("cp932")
        except UnicodeDecodeError:
            abort(400, "CSVの文字コードを確認してください")
    n = services.import_partners_csv(text)
    log("partner.import", detail=f"{n}件")
    flash(f"{n} 件の取引先を取り込みました")
    go("/partners")


@app.route("/partners/export.csv")
@login_required(*EDITORS)
def partners_export():
    buf = io.StringIO()
    buf.write("﻿")
    w = csv.writer(buf)
    w.writerow(["取引先", "フリガナ", "登録番号", "メモ"])
    for p in Partner.select().order_by(Partner.name):
        services.csv_row(w, [p.name, p.kana, p.invoice_no, p.note])
    log("partner.export")
    response.content_type = "text/csv; charset=utf-8"
    response.set_header("Content-Disposition", "attachment; filename=partners.csv")
    return buf.getvalue()


# ---- 月次確認（税理士等） -----------------------------------------------------
@app.route("/monthly", method=["GET", "POST"])
@login_required()
def monthly():
    user = current_user()
    if request.method == "POST":
        if user.role not in ("viewer", "admin"):
            abort(403)
        ym = request.forms.get("ym", "")
        try:
            if dt.datetime.strptime(ym, "%Y-%m").strftime("%Y-%m") != ym:
                abort(400)
        except ValueError:
            abort(400)
        mc = MonthlyCheck.get_or_none(MonthlyCheck.ym == ym)
        if request.forms.get("action") == "uncheck":
            if not mc:
                go("/monthly")
            mc.delete_instance()
            log("monthly.uncheck", ym)
        else:
            if not mc:
                mc = MonthlyCheck(ym=ym, checked_by=user)
            mc.checked_by, mc.checked_at = user, dt.datetime.now().replace(microsecond=0)
            mc.comment = request.forms.getunicode("comment", "")
            mc.save()
            log("monthly.check", ym, mc.comment)
            flash(f"{ym} を確認済みにしました")
        go("/monthly")
    from peewee import fn
    months = {}
    for r in (Record.select(fn.SUBSTR(Record.txn_date, 1, 7).alias("ym"), fn.COUNT(Record.id).alias("c"),
                            fn.SUM(Record.amount).alias("total"))
              .where(Record.status == "active").group_by(fn.SUBSTR(Record.txn_date, 1, 7))):
        if r.ym:
            months[r.ym] = {"count": r.c, "total": r.total or 0}
    today = dt.date.today()
    rows = []
    y, m = today.year, today.month
    for _ in range(15):
        ym = f"{y}-{m:02d}"
        rows.append({"ym": ym, **months.get(ym, {"count": 0, "total": 0}),
                     "check": MonthlyCheck.get_or_none(MonthlyCheck.ym == ym)})
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return render("monthly.html", rows=rows)


# ---- 説明 ------------------------------------------------------------------
@app.route("/help")
@login_required()
def help_page():
    return render("help.html")
