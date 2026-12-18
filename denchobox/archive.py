"""外部マウントに操作ログと訂正削除履歴を追記する。サービス本体とは別の定期ジョブ用。"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

from . import audit, config, vault
from .models import db, History, OpLog

STREAMS = {"history": (History, audit.HISTORY_FIELDS), "oplog": (OpLog, audit.OPLOG_FIELDS)}
MARKER = "archive.dbxa"
BATCH = 500


def directory():
    if not vault.enabled() or not config.AUDIT_DIR:
        raise RuntimeError("保存用鍵と外部保管先 DENCHOBOX_AUDIT_DIR を設定してください")
    path = Path(config.AUDIT_DIR)
    if not path.is_absolute() or not path.is_dir():
        raise RuntimeError("外部保管先をマウントし、絶対パスで指定してください")
    path = path.resolve()
    if any(path.is_relative_to(d) for d in (config.DATA_DIR, config.FILES_DIR,
                                           config.BASE_DIR / "denchobox" / "static")):
        raise RuntimeError("データ・原本・公開領域の外に専用の保管先を用意してください")
    return path


def _publish(path, chunks, purpose):
    # リンクによる新規公開なら並行処理・再実行でも既存の保管物を上書きしない。
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            vault.seal(chunks, f, purpose)
            f.flush()
            os.fsync(f.fileno())
        os.link(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def initialize():
    root = directory()
    if any(root.iterdir()):
        raise RuntimeError("初期化には空の専用ディレクトリが必要です")
    _publish(root / MARKER, [secrets.token_bytes(32)], b"audit-id")


def _read(path, purpose):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("監査保管ファイルが見つかりません")
    with path.open("rb") as f:
        yield from vault.unseal(f, purpose)


def _rows(name, first, last):
    model, fields = STREAMS[name]
    query = model.select().where(model.seq.between(first, last)).order_by(model.seq)
    for row in query.iterator():
        payload = {k: getattr(row, k) for k in fields}
        payload.update(stream=name, prev_hash=row.prev_hash, hash=row.hash)
        yield (audit._canon(payload) + "\n").encode("utf-8")


def _digest(chunks):
    digest = hashlib.sha256()
    for data in chunks:
        digest.update(data)
    return digest.digest()


def status(max_age=15):
    """直近の受領記録だけを検証する。Webプロセスには外部保管先への権限を与えない。"""
    if max_age < 1:
        raise ValueError("許容時間は1分以上にしてください")
    path = config.DATA_DIR / ".audit-state.dbxa"
    if not vault.enabled() or not path.exists():
        return False, "同期の成功記録がありません"
    try:
        receipt = json.loads(b"".join(_read(path, b"audit-state")))
        at = dt.datetime.fromisoformat(receipt["utc"])
        age = (dt.datetime.now(dt.timezone.utc) - at).total_seconds()
        if audit.check_checkpoint(receipt["checkpoint"]):
            return False, "受領時点のハッシュとDBが一致しません。外部保管先を照合してください"
        pending = {}
        for name, (model, _) in STREAMS.items():
            latest = model.select(model.seq).order_by(model.seq.desc()).first()
            pending[name] = (latest.seq if latest else 0) - receipt["counts"][name]
        detail = (f"最終同期 {at.astimezone():%Y-%m-%d %H:%M:%S}。"
                  f"同期後の追加分は履歴 {pending['history']} 件、操作ログ {pending['oplog']} 件")
        if not 0 <= age <= max_age * 60:
            return False, f"{detail}（{max_age} 分以内の成功記録がありません）"
        return True, detail
    except (OSError, KeyError, ValueError, TypeError, RuntimeError):
        return False, "外部保管の受領記録を検証できません"


def _receipt(archive_id, counts=None, checkpoint=None):
    path = config.DATA_DIR / ".audit-state.dbxa"
    if counts is None:
        if not path.exists():
            return {}
        state = json.loads(b"".join(_read(path, b"audit-state")))
        if state["id"] != archive_id.hex():
            raise RuntimeError("外部保管先が前回と異なります")
        return state["counts"]

    data = json.dumps({"id": archive_id.hex(), "counts": counts, "checkpoint": checkpoint,
                       "utc": dt.datetime.now(dt.timezone.utc).isoformat()}).encode()
    fd, name = tempfile.mkstemp(dir=config.DATA_DIR, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            vault.seal([data], f, b"audit-state")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def sync(verify_only=False):
    root = directory()
    archive_id = b"".join(_read(root / MARKER, b"audit-id"))
    prior = _receipt(archive_id)
    counts, checkpoint, next_seq = {}, {}, dict.fromkeys(STREAMS, 1)
    with db.atomic():
        for name, (model, fields) in STREAMS.items():
            count, problems, tail = audit.verify_chain(model, fields)
            if problems:
                raise RuntimeError(f"{name} のハッシュチェーン異常。同期を中止しました")
            counts[name] = count
            checkpoint[name] = {"seq": count, "hash": tail}

        def check(path, name, first, last):
            purpose = b"audit/" + archive_id + path.name.encode("ascii")
            if first != next_seq[name] or last < first or last > counts[name] or last - first >= BATCH:
                raise RuntimeError(f"{name} の欠落、重複、またはDBの巻き戻しを検出しました")
            if _digest(_read(path, purpose)) != _digest(_rows(name, first, last)):
                raise RuntimeError(f"{name} の保管内容とDBが一致しません")
            next_seq[name] = last + 1

        for path in sorted(p for p in root.iterdir() if p.suffix == ".dbxa"):
            if path.name == MARKER:
                continue
            m = re.fullmatch(r"(history|oplog)-(\d{20})-(\d{20})\.dbxa", path.name)
            if not m:
                raise RuntimeError("保管ファイル名が不正です")
            check(path, m[1], int(m[2]), int(m[3]))
        for name in STREAMS:
            if next_seq[name] <= prior.get(name, 0):
                raise RuntimeError(f"{name} の外部保管済み末尾が失われています")
            if verify_only and next_seq[name] <= counts[name]:
                raise RuntimeError(f"{name} に未保管行があります。audit-sync を実行してください")
        if not verify_only:
            for name, count in counts.items():
                while next_seq[name] <= count:
                    first = next_seq[name]
                    last = min(count, first + BATCH - 1)
                    path = root / f"{name}-{first:020d}-{last:020d}.dbxa"
                    purpose = b"audit/" + archive_id + path.name.encode("ascii")
                    _publish(path, _rows(name, first, last), purpose)
                    check(path, name, first, last)
            if b"".join(_read(root / MARKER, b"audit-id")) != archive_id:
                raise RuntimeError("同期中に外部保管先が変更されました")
            _receipt(archive_id, counts, checkpoint)
    return counts


def export_batch(filename, output):
    """DB損失時にも、指定した保管ファイルを新規の JSON Lines として取り出せる。"""
    if not re.fullmatch(r"(history|oplog)-\d{20}-\d{20}\.dbxa", filename):
        raise ValueError("対象の保管ファイル名を指定してください")
    root = directory()
    archive_id = b"".join(_read(root / MARKER, b"audit-id"))
    purpose = b"audit/" + archive_id + filename.encode("ascii")
    fd = os.open(output, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as dst:
            for chunk in _read(root / filename, purpose):
                dst.write(chunk)
    except BaseException:
        Path(output).unlink(missing_ok=True)
        raise
