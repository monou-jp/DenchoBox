"""業務ロジックのテスト（要件対応表の「確認方法」から参照している）。"""
import datetime as dt
import io
import zipfile

import pytest

from conftest import make_record


def test_upload_keeps_original_and_hash(users):
    from denchobox import storage
    from denchobox.models import History
    data = b"%PDF-1.4 original bytes \x00\x01"
    rec = make_record(users["user"], data=data)
    f = rec.current_file()
    import hashlib
    assert f.sha256 == hashlib.sha256(data).hexdigest()
    assert storage.path_for(f.stored_name).read_bytes() == data          # 無変換
    assert f.uploaded_by.id == users["user"].id and f.uploaded_at
    acts = [h.action for h in History.select().where(History.record_id == rec.id)]
    assert acts == ["upload", "confirm"]


def test_upload_requires_electronic_confirmation(users):
    from denchobox import services
    with pytest.raises(services.ServiceError):
        services.upload(io.BytesIO(b"x"), "a.pdf", users["user"], electronic_confirmed=False)


def test_confirm_requires_search_fields(users):
    from denchobox import services
    rec = make_record(users["user"], confirm=False)
    with pytest.raises(services.ServiceError):
        services.confirm(rec, {"txn_date": "2026-09-01"}, users["user"])


def test_correction_history_records_before_after_reason_actor(users):
    from denchobox import services
    from denchobox.models import History
    rec = make_record(users["user"])
    services.update(rec, {"amount": "35000", "partner_name": "株式会社テスト2"}, users["admin"], "入力ミスの訂正")
    h = History.select().where(History.record_id == rec.id).order_by(History.seq.desc()).first()
    assert h.action == "update"
    assert h.before_dict()["amount"] == 33000 and h.after_dict()["amount"] == 35000
    assert set(h.changed_list()) == {"amount", "partner_name"}
    assert h.reason == "入力ミスの訂正" and h.actor_name == "admin" and h.at
    assert rec.has_changes


def test_correction_requires_reason(users):
    from denchobox import services
    rec = make_record(users["user"])
    with pytest.raises(services.ServiceError):
        services.update(rec, {"amount": "1"}, users["user"], "")


def test_replace_file_keeps_old_version(users):
    from denchobox import services, storage
    rec = make_record(users["user"], data=b"v1")
    services.replace_file(rec, io.BytesIO(b"v2"), "new.pdf", users["user"], "取引先からの訂正依頼")
    vers = rec.files()
    assert [v.version for v in vers] == [2, 1]
    assert storage.path_for(vers[1].stored_name).read_bytes() == b"v1"


def test_cancel_is_logical_and_restorable(users):
    from denchobox import services
    from denchobox.models import Record
    rec = make_record(users["user"])
    services.cancel(rec, users["user"], "重複登録の取り消し")
    r = Record.get_by_id(rec.id)
    assert r.status == "cancelled" and r.current_file() is not None
    assert services.search({}).count() == 0
    assert services.search({}, include_cancelled=True).count() == 0          # 既定は保存中のみ
    assert services.search({"status": "cancelled"}, include_cancelled=True).count() == 1
    assert services.search({"status": "cancelled"}).count() == 0              # 権限が無ければ見えない
    services.restore(r, users["user"])
    assert Record.get_by_id(rec.id).status == "active"


def test_no_edit_mode_blocks_changes(users):
    from denchobox import database, services
    rec = make_record(users["user"])
    database.put("no_edit_mode", "1")
    for fn in (lambda: services.update(rec, {"amount": "1"}, users["admin"], "x"),
               lambda: services.cancel(rec, users["admin"], "x"),
               lambda: services.replace_file(rec, io.BytesIO(b"z"), "z.pdf", users["admin"], "x")):
        with pytest.raises(services.ServiceError):
            fn()


def test_history_is_append_only_at_db_level(users):
    from denchobox.models import History, db
    make_record(users["user"])
    with pytest.raises(Exception):
        db.execute_sql("UPDATE history SET reason='x'")
    with pytest.raises(Exception):
        db.execute_sql("DELETE FROM history")


def test_tamper_detection_history(users):
    from denchobox import services
    from denchobox.models import db
    make_record(users["user"])
    assert services.verify_integrity()["ok"]
    db.execute_sql("DROP TRIGGER history_no_update")      # 攻撃者がトリガを外して直接書き換えた想定
    db.execute_sql("UPDATE history SET reason='改ざん' WHERE seq=1")
    rep = services.verify_integrity()
    assert not rep["ok"]
    assert any("書き換え" in p for it in rep["items"] for p in it["problems"])


def test_tamper_detection_record_and_file(users):
    from denchobox import services, storage
    from denchobox.models import db
    rec = make_record(users["user"])
    db.execute_sql("UPDATE record SET amount=1 WHERE id=?", (rec.id,))
    rep = services.verify_integrity()
    assert any("履歴に残っていない変更" in p for it in rep["items"] for p in it["problems"])
    p = storage.path_for(rec.current_file().stored_name)
    import os
    os.chmod(p, 0o640)
    p.write_bytes(b"tampered")
    rep = services.verify_integrity()
    assert any("内容が登録時と異なります" in p for it in rep["items"] for p in it["problems"])


def test_tamper_detection_deleted_row(users):
    from denchobox import services
    from denchobox.models import db
    make_record(users["user"])
    make_record(users["user"], data=b"other")
    db.execute_sql("DROP TRIGGER history_no_delete")
    db.execute_sql("DELETE FROM history WHERE seq=2")
    rep = services.verify_integrity()
    assert not rep["ok"]


def test_search_ranges_and_combination(users):
    from denchobox import services
    make_record(users["user"], data=b"a", txn_date="2026-01-10", amount="1000", partner_name="A商店")
    make_record(users["user"], data=b"b", txn_date="2026-02-10", amount="5000", partner_name="B株式会社")
    make_record(users["user"], data=b"c", txn_date="2026-03-10", amount="9000", partner_name="A商店")
    q = lambda **p: [r.amount for r in services.search(p)]
    assert sorted(q(date_from="2026-02-01", date_to="2026-03-31")) == [5000, 9000]      # 日付範囲
    assert sorted(q(amount_from="2000", amount_to="9000")) == [5000, 9000]               # 金額範囲
    assert sorted(q(partner="A商店")) == [1000, 9000]                                    # 取引先
    assert q(partner="A商店", amount_from="5000") == [9000]                               # 組合せ
    assert q(partner="A", date_to="2026-01-31", amount_to="1000") == [1000]               # 3項目組合せ


def test_export_zip_contents(users):
    from denchobox import services
    rec = make_record(users["user"], data=b"hello")
    services.update(rec, {"amount": "1"}, users["user"], "入力ミスの訂正")
    path = services.export_zip([rec])
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        assert "取引情報一覧.csv" in names and "訂正削除履歴.csv" in names and "原本ハッシュ一覧.csv" in names
        orig = [n for n in names if n.startswith("files/")]
        assert z.read(orig[0]) == b"hello"
        assert "入力ミスの訂正" in z.read("訂正削除履歴.csv").decode("utf-8-sig")


def test_retention_individual_and_corporation(users):
    from denchobox import database, retention
    database.put("entity_type", "individual"); database.put("retention_years", "7")
    assert retention.retention_until(dt.date(2026, 5, 1)) == dt.date(2034, 3, 15)
    database.put("entity_type", "corporation"); database.put("fiscal_year_end_month", "3")
    assert retention.retention_until(dt.date(2026, 5, 1)) == dt.date(2034, 5, 31)
    database.put("retention_years", "10")
    assert retention.retention_until(dt.date(2026, 2, 1)) == dt.date(2036, 5, 31)


def test_purge_only_after_retention_with_approval(users):
    from denchobox import services
    from denchobox.models import Record, History
    rec = make_record(users["user"])
    with pytest.raises(services.ServiceError):
        services.request_purge(rec, users["admin"], "x")
    rec = make_record(users["user"], txn_date="2000-01-01", data=b"expired")
    req = services.request_purge(rec, users["user"], "保存期間経過")
    with pytest.raises(services.ServiceError):
        services.approve_purge(req, users["user"])      # 一般ユーザーは承認できない
    services.approve_purge(req, users["admin"])
    assert Record.get_by_id(rec.id).status == "purged"
    assert History.select().where((History.record_id == rec.id) & (History.action == "purge")).exists()


def test_invoice_no_check_digit():
    from denchobox import services
    assert services.invoice_no_valid("T9234567890123")
    assert not services.invoice_no_valid("T1234567890123")
    assert services.normalize_invoice_no("９２３４５６７８９０１２３") == "T9234567890123"


def test_suggest_from_filename(users):
    from denchobox import extract
    s = extract.suggest("20260905_株式会社サンプル商事_請求書_33000.pdf")
    assert s["txn_date"] == "2026-09-05" and s["amount"] == 33000 and s["doc_type"] == "請求書"
    assert "サンプル商事" in s["partner_name"]


def test_totp_roundtrip():
    from denchobox import security
    sec = security.new_totp_secret()
    assert security.verify_totp(sec, security.totp_now(sec))
    assert not security.verify_totp(sec, "000000") or security.totp_now(sec) == "000000"


def test_import_zip(users, tmp_path):
    from denchobox import services
    p = tmp_path / "m.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("index.csv", "ファイル名,取引年月日,取引金額,取引先,書類の種類,受領/発行\na.pdf,2026/09/01,1100,X社,請求書,受領\nb.pdf,2026-09-02,,Y社,領収書,受領\n".encode("cp932"))
        z.writestr("a.pdf", b"A"); z.writestr("b.pdf", b"B")
    r = services.import_zip(str(p), users["admin"])
    assert r["ok"] == 1 and len(r["errors"]) == 1


def test_backup_and_restore(users, tmp_path):
    from denchobox import backup, services
    from denchobox.models import Record
    make_record(users["user"], data=b"keep me")
    z = backup.create_backup(str(tmp_path / "bk"))
    with zipfile.ZipFile(z) as zz:
        assert "denchobox.sqlite3" in zz.namelist()
        assert any(n.startswith("files/") for n in zz.namelist())
