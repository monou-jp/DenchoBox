"""業務ロジック（画面・CLI・テストから共通で使う）。

方針：法令対応の仕組み（履歴・ハッシュ・保存期限）はすべてここで自動的に処理し、
利用者に追加の操作を求めない。
"""
import csv
import datetime as dt
import io
import json
import os
import re
import tempfile
import unicodedata
import zipfile
from typing import Optional

from peewee import SqliteDatabase, fn

from . import audit, config, vault, database as s, extract, hooks, retention, storage
from .models import FileVersion, History, Partner, PurgeRequest, Record, User, db


class ServiceError(Exception):
    pass


# ---- 補助 ---------------------------------------------------------------
def full_snapshot(rec: Record) -> dict:
    d = rec.snapshot()
    f = rec.current_file()
    d["file_version"] = f.version if f else None
    d["file_sha256"] = f.sha256 if f else None
    d.update(created_at=rec.created_at.isoformat(), created_by_id=rec.created_by_id,
             confirmed_at=rec.confirmed_at.isoformat() if rec.confirmed_at else None,
             electronic_confirmed=rec.electronic_confirmed, record_no=rec.record_no)
    if f:
        d.update(original_name=f.original_name, file_size=f.size, file_mime=f.mime,
                 uploaded_at=f.uploaded_at.isoformat(), uploaded_by_id=f.uploaded_by_id)
    return d


def next_record_no(year: Optional[int] = None) -> str:
    year = year or dt.date.today().year
    with db.atomic():
        n = int(s.get("next_record_seq") or 1)
        while Record.select().where(Record.record_no == f"{year}-{n:06d}").exists():
            n += 1
        s.put("next_record_seq", n + 1)
    return f"{year}-{n:06d}"


def parse_date(v):
    if not v:
        return None
    if isinstance(v, dt.date):
        return v
    v = unicodedata.normalize("NFKC", str(v)).strip().replace("/", "-").replace(".", "-")
    try:
        date = dt.date.fromisoformat(v)
        if date.year > 9967:
            raise ValueError
        return date
    except ValueError:
        raise ServiceError(f"日付の形式が正しくありません: {v[:40]}")


def parse_amount(v):
    if v in (None, ""):
        return None
    if isinstance(v, int):
        return v
    t = unicodedata.normalize("NFKC", str(v)).replace(",", "").replace("¥", "").replace("円", "").strip()
    try:
        amount = int(t)
        if not -(2**63) <= amount < 2**63:
            raise ValueError
        return amount
    except ValueError:
        raise ServiceError(f"金額は数字で入力してください: {v}")


def invoice_no_valid(no: str) -> bool:
    """適格請求書発行事業者登録番号（T + 13桁）のチェックディジット確認。"""
    m = re.fullmatch(r"T(\d{13})", no or "")
    if not m:
        return False
    digits = m.group(1)
    body = digits[1:]
    total = sum(int(c) * (1 if i % 2 == 0 else 2) for i, c in enumerate(reversed(body)))
    return int(digits[0]) == 9 - (total % 9)


def normalize_invoice_no(v: str) -> str:
    v = unicodedata.normalize("NFKC", v or "").upper().replace("-", "").replace(" ", "")
    if v and v[0].isdigit():
        v = "T" + v
    return v


def clean_fields(data: dict) -> dict:
    out = {}
    if "txn_date" in data:
        out["txn_date"] = parse_date(data["txn_date"])
    if "amount" in data:
        out["amount"] = parse_amount(data["amount"])
    for k in ("partner_name", "doc_type", "doc_number", "memo"):
        if k in data:
            out[k] = unicodedata.normalize("NFKC", str(data[k] or "")).strip() if k != "memo" else str(data[k] or "").strip()
    if "direction" in data:
        if data["direction"] not in Record.DIRECTION:
            raise ServiceError("受領／発行の区分が正しくありません")
        out["direction"] = data["direction"]
    if "invoice_no" in data:
        inv = normalize_invoice_no(data["invoice_no"])
        if inv and not re.fullmatch(r"T\d{13}", inv):
            raise ServiceError("登録番号は「T + 13桁の数字」で入力してください")
        out["invoice_no"] = inv
    return out


def _require_complete(rec: Record):
    missing = [Record.FIELD_LABELS[k] for k in ("txn_date", "amount", "partner_name") if getattr(rec, k) in (None, "")]
    if missing:
        raise ServiceError("検索に必要な項目が未入力です: " + "、".join(missing))


def _require_editor(user):
    if not user.active or not user.can_edit:
        raise ServiceError("登録権限がありません")


def _edit_allowed(rec: Record):
    if rec.status == "purged":
        raise ServiceError("廃棄済みのデータは変更できません")
    if rec.status in ("active", "cancelled") and s.get_bool("no_edit_mode"):
        raise ServiceError("「訂正削除できないモード」のため、確定後のデータは変更できません")


# ---- 登録 ---------------------------------------------------------------
def save_original(fileobj, filename, user):
    _require_editor(user)
    filename = (filename or "").replace("\\", "/").split("/")[-1]
    if not filename or len(filename) > 255 or re.search(r"[\x00-\x1f\x7f]", filename):
        raise ServiceError("ファイル名を確認してください")
    ext = filename.rpartition(".")[2].lower() if "." in filename else ""
    allowed = {e.strip().lower() for e in s.get("allowed_ext").split(",") if e.strip()}
    if ext not in allowed:
        raise ServiceError("この形式は登録できません。管理者設定で許可できます。")
    try:
        return filename, *storage.store_stream(fileobj)
    except ValueError as exc:
        raise ServiceError(str(exc)) from exc


def upload(fileobj, filename: str, user: User, electronic_confirmed: bool) -> Record:
    if not electronic_confirmed:
        raise ServiceError("電子で受け取った（または発行した）データであることの確認が必要です。紙の書類をスキャン・撮影したものは対象外です。")
    filename, stored, sha, size = save_original(fileobj, filename, user)
    with db.atomic():
        rec = Record.create(record_no=next_record_no(), created_by=user, electronic_confirmed=True,
                            status="draft", direction="received")
        fv = FileVersion.create(record=rec, version=1, original_name=filename, stored_name=stored,
                                sha256=sha, size=size, mime=storage.guess_mime(filename), uploaded_by=user)
        audit.add_history(rec, "upload", {}, full_snapshot(rec), actor=user)
    hooks.call("file_stored", fv, user)
    return rec


def suggestions(rec: Record, data=None) -> dict:
    f = rec.current_file()
    if not f:
        return {}
    names = [p.name for p in Partner.select(Partner.name).where(Partner.active == True)]  # noqa: E712
    return extract.suggest(f.original_name, io.BytesIO(data if data is not None else storage.verified_bytes(f)), f.mime, names)


def _apply(rec: Record, fields: dict):
    for k, v in fields.items():
        setattr(rec, k, v)
    if "txn_date" in fields:
        deadline = retention.retention_until(rec.txn_date)
        if not rec.confirmed_at or not rec.retention_until or (deadline and deadline > rec.retention_until):
            rec.retention_until = deadline
    rec.updated_at = dt.datetime.now().replace(microsecond=0)


def save_draft(rec: Record, data: dict, user: User):
    _require_editor(user)
    if rec.status != "draft":
        raise ServiceError("確定済みのデータです")
    before = full_snapshot(rec)
    with db.atomic():
        _apply(rec, clean_fields(data))
        rec.save()
        after = full_snapshot(rec)
        if before != after:
            audit.add_history(rec, "draft_update", before, after, actor=user)
    return rec


def confirm(rec: Record, data: dict, user: User):
    _require_editor(user)
    if rec.status != "draft":
        raise ServiceError("確定済みのデータです")
    before = full_snapshot(rec)
    with db.atomic():
        _apply(rec, clean_fields(data))
        _require_complete(rec)
        rec.status = "active"
        rec.confirmed_at = dt.datetime.now().replace(microsecond=0)
        rec.save()
        audit.add_history(rec, "confirm", before, full_snapshot(rec), actor=user)
        _remember_partner(rec)
    hooks.call("record_confirmed", rec, user)
    return rec


def _remember_partner(rec: Record):
    if rec.partner_name:
        p, created = Partner.get_or_create(name=rec.partner_name)
        if rec.invoice_no and not p.invoice_no:
            p.invoice_no = rec.invoice_no
            p.save()


# ---- 訂正・差し替え・取り消し ------------------------------------------
def update(rec: Record, data: dict, user: User, reason: str):
    _require_editor(user)
    _edit_allowed(rec)
    if rec.status == "draft":
        return save_draft(rec, data, user)
    reason = (reason or "").strip()
    if not reason:
        raise ServiceError("訂正の理由を入力してください")
    before = full_snapshot(rec)
    with db.atomic():
        _apply(rec, clean_fields(data))
        _require_complete(rec)
        after = full_snapshot(rec)
        if before == after:
            return rec
        rec.has_changes = True
        rec.save()
        audit.add_history(rec, "update", before, after, reason=reason, actor=user)
    hooks.call("record_updated", rec, before, after, user)
    return rec


def replace_file(rec: Record, fileobj, filename: str, user: User, reason: str):
    _require_editor(user)
    _edit_allowed(rec)
    reason = (reason or "").strip()
    if rec.status != "draft" and not reason:
        raise ServiceError("差し替えの理由を入力してください")
    filename, stored, sha, size = save_original(fileobj, filename, user)
    before = full_snapshot(rec)
    with db.atomic():
        last = rec.current_file()
        fv = FileVersion.create(record=rec, version=(last.version + 1 if last else 1), original_name=filename,
                                stored_name=stored, sha256=sha, size=size, mime=storage.guess_mime(filename),
                                uploaded_by=user, reason=reason)
        if rec.status != "draft":
            rec.has_changes = True
        rec.updated_at = dt.datetime.now().replace(microsecond=0)
        rec.save()
        audit.add_history(rec, "file_replace", before, full_snapshot(rec), reason=reason, actor=user)
    hooks.call("file_stored", fv, user)
    return fv


def cancel(rec: Record, user: User, reason: str):
    """「取り消し」= 論理削除。データも原本も残り、権限者は内容を確認でき、元に戻せる。"""
    _require_editor(user)
    _edit_allowed(rec)
    if rec.status == "cancelled":
        return rec
    reason = (reason or "").strip()
    if not reason:
        raise ServiceError("取り消しの理由を入力してください")
    before = full_snapshot(rec)
    with db.atomic():
        was_draft = rec.status == "draft"
        rec.status = "cancelled"
        if not was_draft:
            rec.has_changes = True
        rec.updated_at = dt.datetime.now().replace(microsecond=0)
        rec.save()
        audit.add_history(rec, "cancel", before, full_snapshot(rec), reason=reason, actor=user)
    return rec


def restore(rec: Record, user: User, reason: str = "取り消しの解除"):
    _require_editor(user)
    _edit_allowed(rec)
    if rec.status != "cancelled":
        return rec
    before = full_snapshot(rec)
    with db.atomic():
        rec.status = "active" if rec.confirmed_at else "draft"
        rec.updated_at = dt.datetime.now().replace(microsecond=0)
        rec.save()
        audit.add_history(rec, "restore", before, full_snapshot(rec), reason=reason, actor=user)
    return rec


# ---- 保存期間経過後の廃棄 ----------------------------------------------
def purge_candidates(today=None):
    today = today or dt.date.today()
    return (Record.select().where(Record.confirmed_at.is_null(False) & (Record.retention_until.is_null(False)) & (Record.retention_until < today)
                                  & (Record.status.in_(["active", "cancelled"])))
            .order_by(Record.retention_until))


def _purge_allowed(rec):
    if (rec.status not in ("active", "cancelled") or not rec.confirmed_at
            or not rec.retention_until or rec.retention_until >= dt.date.today()):
        raise ServiceError("確定済みで保存期限を過ぎたデータのみ廃棄できます")
    if config.DEMO_MODE:
        raise ServiceError("デモでは廃棄できません")


def request_purge(rec: Record, user: User, reason: str):
    with audit._tx():
        rec = Record.get_by_id(rec.id)
        _purge_allowed(rec)
        if not user.active or not user.can_edit:
            raise ServiceError("廃棄を申請する権限がありません")
        if PurgeRequest.select().where(PurgeRequest.record == rec, PurgeRequest.state == "pending").exists():
            raise ServiceError("すでに廃棄申請があります")
        return PurgeRequest.create(record=rec, requested_by=user, reason=reason or "保存期間経過")


def approve_purge(req: PurgeRequest, admin: User):
    """廃棄の記録がコミットされるまで原本を削除しない。"""
    if db.in_transaction():
        raise ServiceError("廃棄処理は単独で実行してください")
    with audit._tx():
        admin = User.get_by_id(admin.id)
        req = PurgeRequest.get_by_id(req.id)
        if not admin.active or not admin.is_admin or req.state != "pending":
            raise ServiceError("承認待ちの申請を管理者のみ承認できます")
        if req.requested_by_id == admin.id:
            raise ServiceError("申請者とは別の管理者が承認してください")
        rec = req.record
        _purge_allowed(rec)
        if not verify_integrity(check_files=False)["ok"]:
            raise ServiceError("整合性に異常があります。廃棄を中止しました")
        before = full_snapshot(rec)
        names = {fv.stored_name for fv in rec.files()}
        FileVersion.update(purged=True).where(FileVersion.record == rec).execute()
        rec.status = "purged"
        rec.updated_at = dt.datetime.now().replace(microsecond=0)
        rec.save()
        req.state, req.approved_by, req.approved_at = "done", admin, rec.updated_at
        req.save()
        audit.add_history(rec, "purge", before, full_snapshot(rec),
                          reason=f"申請者:{req.requested_by.name} 理由:{req.reason}", actor=admin)
    try:
        with audit._tx():
            for name in names:
                if not FileVersion.select().where(FileVersion.stored_name == name, FileVersion.purged == False).exists():
                    storage.remove(name)
    except OSError as exc:
        audit.oplog("purge.cleanup_failed", rec.record_no, user=admin)
        raise ServiceError("廃棄を記録しましたが物理削除に失敗しました。保存先を確認してください") from exc
    return rec


# ---- タイムスタンプ（拡張） --------------------------------------------
def apply_timestamp(fv: FileVersion, user: Optional[User] = None):
    if hooks.timestamp_provider is None:
        raise ServiceError("タイムスタンプ連携プラグインが設定されていません")
    token, at = hooks.timestamp_provider.stamp(fv.sha256)
    FileVersion.update(timestamp_token=token, timestamp_at=at).where(FileVersion.id == fv.id).execute()
    snap = full_snapshot(fv.record)
    audit.add_history(fv.record, "timestamp", snap, snap, reason=f"版{fv.version} {at}", actor=user)


# ---- 検索 ---------------------------------------------------------------
def search(params: dict, include_cancelled=False, include_drafts=False):
    q = Record.select()
    allowed = ["active"]
    if include_cancelled:
        allowed += ["cancelled", "purged"]
    if include_drafts:
        allowed.append("draft")
    st = params.get("status")
    if st == "all":
        statuses = allowed
    elif st in allowed:
        statuses = [st]
    else:
        statuses = ["active"]          # 既定は「保存中」のみ
    q = q.where(Record.status.in_(statuses))
    df, dt_ = params.get("date_from"), params.get("date_to")
    if df:
        q = q.where(Record.txn_date >= parse_date(df))
    if dt_:
        q = q.where(Record.txn_date <= parse_date(dt_))
    af, at = params.get("amount_from"), params.get("amount_to")
    if af not in (None, ""):
        q = q.where(Record.amount >= parse_amount(af))
    if at not in (None, ""):
        q = q.where(Record.amount <= parse_amount(at))
    if params.get("partner"):
        q = q.where(Record.partner_name.contains(unicodedata.normalize("NFKC", params["partner"]).strip()))
    if params.get("doc_type"):
        q = q.where(Record.doc_type == params["doc_type"])
    if params.get("direction") in Record.DIRECTION:
        q = q.where(Record.direction == params["direction"])
    if params.get("q"):
        kw = params["q"].strip()
        q = q.where(Record.memo.contains(kw) | Record.record_no.contains(kw) | Record.doc_number.contains(kw)
                    | Record.invoice_no.contains(kw) | Record.partner_name.contains(kw))
    order = {"date_asc": Record.txn_date.asc(), "amount_desc": Record.amount.desc(),
             "amount_asc": Record.amount.asc(), "new": Record.id.desc()}.get(params.get("sort"), Record.txn_date.desc())
    if not include_drafts:
        q = q.where(Record.confirmed_at.is_null(False))
    return q.order_by(order, Record.id.desc())


# ---- 整合性チェック ----------------------------------------------------
def verify_integrity(check_files=True, checkpoint=None) -> dict:
    with db.atomic():
        return _verify_integrity(check_files, checkpoint)


def _verify_integrity(check_files, checkpoint):
    report = {"at": dt.datetime.now().replace(microsecond=0), "ok": True, "items": []}

    def add(name, ok, detail, problems=()):
        report["items"].append({"name": name, "ok": ok, "detail": detail, "problems": list(problems)[:200]})
        if not ok:
            report["ok"] = False

    if isinstance(db.obj, SqliteDatabase):
        issues = s.check_sqlite(db.connection())
        add("SQLite の構造と追記制限", not issues, "DB・外部キー・保護トリガを検査", issues)

    n, probs, tail = audit.verify_history()
    add("訂正削除履歴のハッシュチェーン", not probs, f"{n} 件を検証。末尾ハッシュ {tail[:16]}…", probs)
    report["history_tail"] = tail
    report["history_count"] = n
    n, probs, tail = audit.verify_oplog()
    add("操作ログのハッシュチェーン", not probs, f"{n} 件を検証。末尾ハッシュ {tail[:16]}…", probs)
    report["oplog_tail"] = tail

    report["oplog_count"] = n
    if checkpoint is not None:
        issues = audit.check_checkpoint(checkpoint)
        add("外部保管した履歴・操作ログとの一致", not issues, "保存時点の連番とハッシュを照合", issues)

    snaps, versions, mism = {}, {}, []
    for h in History.select().order_by(History.seq).iterator():
        try:
            snap = h.after_dict()
            if not isinstance(snap, dict):
                raise ValueError
            previous = snaps.get(h.record_id, {})
            before = h.before_dict()
            if not isinstance(before, dict) or any(before.get(k) != v for k, v in previous.items()):
                mism.append(f"#{h.seq}: 直前の履歴と変更前の情報が一致しません")
            snaps[h.record_id] = snap
            if h.action in ("upload", "file_replace"):
                versions[(h.record_id, int(snap["file_version"]))] = (h, snap)
        except (KeyError, ValueError, TypeError):
            mism.append(f"#{h.seq}: 履歴の形式が不正です")
    for r in Record.select():
        hs = snaps.pop(r.id, None)
        cur = json.loads(audit._canon(full_snapshot(r)))
        if hs is None:
            mism.append(f"{r.record_no}: 履歴がありません")
        else:
            # 旧版の履歴は記録された項目だけを照合する。
            diff = [Record.FIELD_LABELS.get(k, k) for k in hs if cur.get(k) != hs[k]]
            if diff:
                mism.append(f"{r.record_no}: 履歴に残っていない変更があります（{'、'.join(diff)}）")
    for rid in snaps:
        mism.append(f"ID {rid}: 履歴に対応する取引がありません")
    for fv in FileVersion.select(FileVersion, Record).join(Record):
        item = versions.pop((fv.record_id, fv.version), None)
        if item:
            h, snap = item
            meta = {"original_name": fv.original_name, "file_size": fv.size, "file_mime": fv.mime,
                    "uploaded_at": fv.uploaded_at.isoformat(), "uploaded_by_id": fv.uploaded_by_id}
            if (fv.sha256 == snap.get("file_sha256") and fv.stored_name == storage.stored_path(fv.sha256)
                    and fv.purged == (fv.record.status == "purged") and fv.record.record_no == h.record_no
                    and fv.reason == h.reason and fv.uploaded_by_id == h.actor_id
                    and all(snap.get(k, v) == v for k, v in meta.items())):
                continue
        mism.append(f"ID {fv.record_id} 版{fv.version}: 原本の登録情報が履歴と一致しません")
    for rid, version in versions:
        mism.append(f"ID {rid} 版{version}: 原本の版情報がありません")
    add("取引情報と履歴の一致", not mism, f"{Record.select().count()} 件を照合", mism)

    if check_files:
        bad = []
        cnt = 0
        for fv in FileVersion.select().where(FileVersion.purged == False):  # noqa: E712
            cnt += 1
            try:
                got = storage.sha256_of(fv.stored_name)
            except (OSError, ValueError):
                got = None
            if got is None:
                bad.append(f"ID {fv.record_id} 版{fv.version}: 原本ファイルが見つかりません")
            elif got != fv.sha256:
                bad.append(f"ID {fv.record_id} 版{fv.version}: 原本ファイルの内容が登録時と異なります")
        add("原本ファイルのハッシュ値", not bad, f"{cnt} ファイルを再計算して照合", bad)
    return report


# ---- 一括出力 ----------------------------------------------------------
RECORD_COLUMNS = [
    ("整理番号", lambda r: r.record_no), ("取引年月日", lambda r: r.txn_date.isoformat() if r.txn_date else ""),
    ("取引金額", lambda r: r.amount if r.amount is not None else ""), ("取引先", lambda r: r.partner_name),
    ("書類の種類", lambda r: r.doc_type), ("受領/発行", lambda r: r.direction_label),
    ("登録番号", lambda r: r.invoice_no), ("書類番号", lambda r: r.doc_number), ("メモ", lambda r: r.memo),
    ("状態", lambda r: r.status_label), ("変更履歴", lambda r: "あり" if r.has_changes else ""),
    ("保存期限", lambda r: r.retention_until.isoformat() if r.retention_until else ""),
    ("登録日時", lambda r: r.created_at.isoformat(sep=" ")),
    ("原本ファイル名", lambda r: (r.current_file().original_name if r.current_file() else "")),
    ("原本SHA-256", lambda r: (r.current_file().sha256 if r.current_file() else "")),
    ("原本の版数", lambda r: (r.current_file().version if r.current_file() else "")),
]


def record_columns():
    cols = list(RECORD_COLUMNS)
    hooks.call("export_columns", cols)
    return cols


def csv_row(writer, values):
    def safe(v):
        if isinstance(v, str) and unicodedata.normalize("NFKC", v).lstrip().startswith(("=", "+", "-", "@")):
            return "'" + v
        return v
    writer.writerow([safe(v) for v in values])


def records_csv(records, bom=True, include_hash=True) -> str:
    buf = io.StringIO()
    if bom:
        buf.write("﻿")
    w = csv.writer(buf)
    cols = record_columns()
    if not include_hash:
        cols = [c for c in cols if c[0] != "原本SHA-256"]
    w.writerow([c[0] for c in cols])
    for r in records:
        csv_row(w, [c[1](r) for c in cols])
    return buf.getvalue()


def display_value(v, key):
    if v is None or v == "":
        return ""
    if key == "status":
        return Record.STATUS.get(v, v)
    if key == "direction":
        return Record.DIRECTION.get(v, v)
    return v


def history_csv(record_ids=None, bom=True) -> str:
    buf = io.StringIO()
    if bom:
        buf.write("﻿")
    w = csv.writer(buf)
    w.writerow(["連番", "日時", "整理番号", "操作", "変更項目", "変更前", "変更後", "理由", "実行者", "ハッシュ"])
    q = History.select().order_by(History.seq)
    if record_ids is not None:
        q = q.where(History.record_id.in_(list(record_ids)))
    for h in q:
        ch = [k for k in h.changed_list() if k != "file_sha256"] or h.changed_list()
        b, a = h.before_dict(), h.after_dict()
        csv_row(w, [h.seq, h.at.isoformat(sep=" "), h.record_no, h.action_label,
                    "、".join(Record.FIELD_LABELS.get(k, k) for k in ch),
                    " / ".join(f"{Record.FIELD_LABELS.get(k, k)}={display_value(b.get(k), k)}" for k in ch),
                    " / ".join(f"{Record.FIELD_LABELS.get(k, k)}={display_value(a.get(k), k)}" for k in ch),
                    h.reason, h.actor_name, h.hash])
    return buf.getvalue()


def export_zip(records, all_versions=True, include_history=True) -> str:
    """原本ファイル＋取引情報一覧CSV＋訂正削除履歴CSV＋ハッシュ一覧をZIPにまとめ、一時ファイルのパスを返す。"""
    records = list(records)
    fd, path = tempfile.mkstemp(suffix=".dbx" if vault.enabled() else ".zip")
    try:
        manifest = io.StringIO()
        manifest.write("﻿整理番号,版,ZIP内パス,元のファイル名,SHA-256,サイズ,登録日時\n")
        mw = csv.writer(manifest)
        with vault.archive_output(fd, b"export") as out, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for r in records:
                vers = r.files() if all_versions else [r.current_file()]
                for fv in vers:
                    if not fv or fv.purged:
                        continue
                    safe = re.sub(r'[\\/:*?"<>|]', "_", fv.original_name)
                    arc = f"files/{r.record_no}/v{fv.version}_{safe}"
                    try:
                        z.writestr(arc, storage.verified_bytes(fv))
                    except (OSError, ValueError) as exc:
                        raise ServiceError("原本の整合性に問題があります") from exc
                    csv_row(mw, [r.record_no, fv.version, arc, fv.original_name, fv.sha256, fv.size,
                                 fv.uploaded_at.isoformat(sep=" ")])
            z.writestr("取引情報一覧.csv", records_csv(records, include_hash=include_history))
            if include_history:
                z.writestr("訂正削除履歴.csv", history_csv([r.id for r in records]))
                z.writestr("原本ハッシュ一覧.csv", manifest.getvalue())
            z.writestr("README.txt", (
                "DenchoBox 一括出力\n"
                f"出力日時: {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n"
                f"事業者: {s.get('business_name')}\n"
                f"件数: {len(records)}\n\n"
                "取引情報一覧.csv … 取引年月日・取引金額・取引先などの一覧（Excelで開けます）\n"
                "訂正削除履歴.csv（監査権限がある場合のみ） … 訂正・差し替え・取り消しの記録（変更前と変更後の値・理由・実行者）\n"
                "原本ハッシュ一覧.csv（監査権限がある場合のみ） … 各原本の SHA-256。files/ 内のファイルと照合できます\n"
                "files/<整理番号>/v<版>_<元のファイル名> … 原本（受け取ったまま・無変換）\n"))
    except BaseException:
        os.unlink(path)
        raise
    return path


# ---- CSV/ZIP 取り込み（移行用） ----------------------------------------
IMPORT_HEADERS = {"取引年月日": "txn_date", "取引金額": "amount", "取引先": "partner_name",
                  "書類の種類": "doc_type", "受領/発行": "direction", "登録番号": "invoice_no",
                  "書類番号": "doc_number", "メモ": "memo", "ファイル名": "file"}


def import_zip(zip_path: str, user: User) -> dict:
    """index.csv（上記の見出し）と原本ファイルを入れた ZIP を一括登録する。
    既存の Excel 台帳＋フォルダ保存からの移行用。"""
    result = {"ok": 0, "errors": []}
    with zipfile.ZipFile(zip_path) as z:
        names = {}
        for info in z.infolist():
            if info.is_dir():
                continue
            name = info.filename.rsplit("/", 1)[-1]
            if name in names or len(names) >= 5001 or info.flag_bits & 1:
                raise ServiceError("同名・暗号化ファイルまたは件数超過があります")
            names[name] = info
        idx = names.get("index.csv")
        if not idx:
            raise ServiceError("ZIP の中に index.csv がありません")
        if idx.file_size > 2 * 1024**2:
            raise ServiceError("index.csv は2MBまでです")
        raw = z.read(idx)
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp932")
        rows = list(csv.DictReader(io.StringIO(text)))
        if len(rows) > 5000 or sum(names[r["ファイル名"]].file_size for r in rows
                                   if r.get("ファイル名") in names) > 512 * 1024**2:
            raise ServiceError("ZIPの展開上限は5000件・512MBです")
        for i, row in enumerate(rows, start=2):
            data = {IMPORT_HEADERS[k]: v for k, v in row.items() if k in IMPORT_HEADERS}
            fname = data.pop("file", "")
            d = data.get("direction", "")
            data["direction"] = "issued" if d in ("発行", "issued") else "received"
            if fname not in names:
                result["errors"].append(f"{i}行目: ファイル {fname} が ZIP にありません")
                continue
            try:
                if d not in ("", "発行", "issued", "受領", "received"):
                    raise ServiceError("受領/発行の区分を確認してください")
                _require_complete(Record(**clean_fields(data)))
                with db.atomic(), z.open(names[fname]) as fobj:
                    rec = upload(fobj, fname, user, electronic_confirmed=True)
                    confirm(rec, data, user)
                result["ok"] += 1
            except ServiceError as e:
                result["errors"].append(f"{i}行目: {e}")
    return result


def import_partners_csv(text: str) -> int:
    n = 0
    for row in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        name = (row.get("取引先") or row.get("name") or "").strip()
        if not name:
            continue
        p, _ = Partner.get_or_create(name=name)
        p.kana = row.get("フリガナ", p.kana) or p.kana
        inv = normalize_invoice_no(row.get("登録番号", "") or "")
        if inv:
            p.invoice_no = inv
        p.note = row.get("メモ", p.note) or p.note
        p.save()
        n += 1
    return n


def stats():
    base = Record.select().where(Record.status == "active")
    ym = dt.date.today().strftime("%Y-%m")
    return {
        "active": base.count(),
        "drafts": Record.select().where(Record.status == "draft").count(),
        "this_month": base.where(fn.strftime("%Y-%m", Record.created_at) == ym).count()
        if db.obj.__class__.__name__.startswith("Sqlite") else None,
        "changed": base.where(Record.has_changes == True).count(),  # noqa: E712
    }
