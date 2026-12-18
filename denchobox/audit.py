"""訂正削除履歴（History）と操作ログ（OpLog）のハッシュチェーン。

各行の hash = SHA-256( prev_hash + 正規化した行内容 )。
途中の1行でも書き換え・削除・挿入されると、それ以降の検証が一致しなくなる。
最新行の hash（チェーン末尾）を紙やメールに控えておけば、
「末尾ごと作り直す」改ざんも検知できる（管理画面の整合性チェックに表示）。
"""
import datetime as dt
import hashlib
import json

from peewee import IntegrityError, SqliteDatabase

from .models import History, OpLog, PurgeRequest, db

GENESIS = "0" * 64


def _canon(d: dict) -> str:
    def conv(v):
        if isinstance(v, (dt.date, dt.datetime)):
            return v.isoformat()
        return v
    return json.dumps({k: conv(v) for k, v in d.items()}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(prev: str, payload: dict) -> str:
    return hashlib.sha256((prev + "|" + _canon(payload)).encode("utf-8")).hexdigest()


HISTORY_FIELDS = ["seq", "record_id", "record_no", "action", "before", "after", "changed",
                  "reason", "actor_id", "actor_name", "at"]
OPLOG_FIELDS = ["seq", "at", "user_id", "user_name", "ip", "action", "target", "detail"]


def _tx():
    if isinstance(db.obj, SqliteDatabase):
        return db.atomic("IMMEDIATE")
    return db.atomic()


def _append(model, fields, values: dict):
    for _ in range(5):
        try:
            with _tx():
                last = model.select().order_by(model.seq.desc()).first()
                seq = (last.seq + 1) if last else 1
                prev = last.hash if last else GENESIS
                values = dict(values, seq=seq)
                values.setdefault("at", dt.datetime.now().replace(microsecond=0))
                payload = {k: values.get(k) for k in fields}
                return model.create(prev_hash=prev, hash=_hash(prev, payload), **values)
        except IntegrityError:
            continue
    raise RuntimeError("履歴の追記に失敗しました（競合）")


def add_history(record, action, before: dict, after: dict, reason="", actor=None):
    def same(a, b):
        return (a in (None, "") and b in (None, "")) or a == b
    changed = sorted(k for k in set(before) | set(after) if not same(before.get(k), after.get(k)))
    if action != "purge":
        # 申請後の訂正や差し替えについては再度の確認が必要。
        PurgeRequest.update(state="rejected").where(
            PurgeRequest.record == record, PurgeRequest.state == "pending").execute()
    return _append(History, HISTORY_FIELDS, {
        "record_id": record.id, "record_no": record.record_no, "action": action,
        "before": _canon(before), "after": _canon(after), "changed": json.dumps(changed),
        "reason": reason or "", "actor_id": actor.id if actor else None,
        "actor_name": actor.name if actor else "system",
    })


def oplog(action, target="", detail="", user=None, ip=""):
    return _append(OpLog, OPLOG_FIELDS, {
        "user_id": user.id if user else None, "user_name": user.name if user else "",
        "ip": ip or "", "action": action, "target": str(target), "detail": detail or "",
    })


def verify_chain(model, fields):
    """チェーン全体を検証し、(件数, 異常リスト, 末尾hash) を返す。"""
    problems = []
    prev = GENESIS
    expected_seq = 1
    count = 0
    for row in model.select().order_by(model.seq).iterator():
        count += 1
        if row.seq != expected_seq:
            problems.append(f"#{row.seq}: 連番が飛んでいます（{expected_seq} があるはず）— 行の削除・挿入の可能性")
            expected_seq = row.seq
        if row.prev_hash != prev:
            problems.append(f"#{row.seq}: 直前の行とつながっていません — 行の削除・差し替えの可能性")
        payload = {k: getattr(row, k) for k in fields}
        if _hash(row.prev_hash, payload) != row.hash:
            problems.append(f"#{row.seq}: 内容がハッシュと一致しません — 行の書き換えの可能性")
        prev = row.hash
        expected_seq += 1
    return count, problems, prev


def verify_history():
    return verify_chain(History, HISTORY_FIELDS)


def verify_oplog():
    return verify_chain(OpLog, OPLOG_FIELDS)


def checkpoint(report):
    return {name: {"seq": report[name + "_count"], "hash": report[name + "_tail"]}
            for name in ("history", "oplog")}


def check_checkpoint(saved):
    problems = []
    for name, model in (("history", History), ("oplog", OpLog)):
        try:
            seq = saved[name]["seq"]
            digest = saved[name]["hash"]
            if type(seq) is not int or seq < 0:
                raise ValueError
            row = model.get_or_none(model.seq == seq) if seq else None
            if (seq and not row) or (row.hash if row else GENESIS) != digest:
                problems.append(f"{name} #{seq}: 外部の控えと一致しません")
        except (TypeError, KeyError, ValueError, OverflowError):
            problems.append(f"{name}: 控えの形式が不正です")
    return problems
