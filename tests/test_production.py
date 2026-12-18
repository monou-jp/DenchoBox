"""本番用 SQLite 暗号化と外部監査の結合テスト。"""
import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from conftest import login, make_record
from denchobox import archive, audit, backup, config, database, migration, services, storage, vault
from denchobox.models import db, Record, Session, User


@pytest.fixture
def encrypted(env, monkeypatch):
    key = env / "master.key"
    data = env / "data"
    mirror = env / "remote"
    mirror.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "FILES_DIR", data / "files")
    monkeypatch.setattr(config, "KEY_FILE", key)
    monkeypatch.setattr(config, "AUDIT_DIR", mirror)
    vault.generate(key)
    database.connect()
    database.create_tables()
    return key


def test_key_rules(env, monkeypatch):
    with pytest.raises(ValueError):
        vault.generate(env / "inside.key")
    monkeypatch.setattr(config, "PRODUCTION", True)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    with pytest.raises(RuntimeError):
        database.connect()
    monkeypatch.setattr(config, "KEY_FILE", env.parent / "missing.key")
    with pytest.raises(FileNotFoundError):
        database.connect()
    with pytest.raises(RuntimeError):
        database.connect("sqlite:///bad.db")


def test_wrong_key(encrypted, monkeypatch):
    with pytest.raises(FileExistsError):
        vault.generate(encrypted)
    wrong = encrypted.with_name("wrong.key")
    vault.generate(wrong)
    monkeypatch.setattr(config, "KEY_FILE", wrong)
    database.connect()
    with pytest.raises(RuntimeError):
        db.connect()


def test_encrypted_roundtrip(encrypted, users, app, tmp_path):
    original = b"test-private-file-contents" * 24000
    rec = make_record(users["user"], data=original, partner_name="private-company-abcdef")
    name = rec.current_file().stored_name
    assert original[:45] not in storage.path_for(name).read_bytes()
    dbfile = config.DATA_DIR / "denchobox.sqlite3"
    for p in config.DATA_DIR.glob("denchobox.sqlite3*"):
        assert b"private-company-abcdef" not in p.read_bytes()
    with pytest.raises(sqlite3.DatabaseError):
        con = sqlite3.connect(f"{dbfile.as_uri()}?mode=ro", uri=True)
        try:
            con.execute("SELECT * FROM record").fetchall()
        finally:
            con.close()
    home = login(app, "admin")
    app.get(f"/records/{rec.id}", status=200)
    assert app.get(f"/records/{rec.id}/file/1").body == original
    with zipfile.ZipFile(io.BytesIO(app.get("/search/export.zip").body)) as z:
        assert z.read(next(n for n in z.namelist() if n.startswith("files/"))) == original
    r = app.post("/admin/backup", {"_csrf": home.forms[0]["_csrf"].value, "password": "pass-word-123"})
    assert r.content_type == "application/octet-stream" and ".dbx" in r.headers["Content-Disposition"]
    assert not zipfile.is_zipfile(io.BytesIO(r.body))
    assert original[:45] not in r.body and name.encode() not in r.body
    p = tmp_path / "backup.dbx"
    for bad in [r.body[:-1], r.body + b"extra", r.body[:65] + bytes([r.body[65] ^ 1]) + r.body[66:]]:
        p.write_bytes(bad)
        with pytest.raises(ValueError):
            backup.restore_backup(p, force=True)
        assert Session.select().exists()
    p.write_bytes(r.body)
    backup.restore_backup(p, force=True)
    assert not Session.select().exists()
    assert storage.verified_bytes(Record.get_by_id(rec.id).current_file()) == original
    assert services.verify_integrity()["ok"]


def test_bad_ciphertext_and_preview(encrypted, users, app):
    rec = make_record(users["user"], name="test.csv", data=b"example,protectedcontent\n", confirm=False)
    login(app, "keiri")
    assert "protectedcontent" in app.get(f"/records/{rec.id}").text
    target = storage.path_for(rec.current_file().stored_name)
    target.chmod(0o600)
    target.write_bytes(target.read_bytes()[:-1])
    app.get(f"/records/{rec.id}", status=409)
    app.get(f"/records/{rec.id}/file/1", status=409)
    assert not services.verify_integrity()["ok"]
    with pytest.raises(ValueError):
        backup.create_backup(config.DATA_DIR / "backup")


def test_archive_and_replay(encrypted, users, tmp_path, monkeypatch):
    root = config.AUDIT_DIR
    make_record(users["user"])
    audit.oplog("login", detail="sensitive-event")
    with pytest.raises(RuntimeError):
        archive.sync()
    archive.initialize()
    monkeypatch.setattr(archive, "BATCH", 1)
    assert archive.sync() == {"history": 2, "oplog": 1}
    first = next(root.glob("oplog-*"))
    original = first.read_bytes()
    assert b"sensitive-event" not in original
    audit.oplog("logout")
    with pytest.raises(RuntimeError):
        archive.sync(verify_only=True)
    assert archive.sync()["oplog"] == 2
    assert first.read_bytes() == original
    assert archive.sync(verify_only=True)["history"] == 2
    output = tmp_path / "report.jsonl"
    archive.export_batch(first.name, output)
    assert json.loads(output.read_text(encoding="utf-8"))["detail"] == "sensitive-event"
    tail = sorted(root.glob("oplog-*"))[-1]
    tail.unlink()
    with pytest.raises(RuntimeError):
        archive.sync()
    first.write_bytes(original[:-1])
    with pytest.raises(ValueError):
        archive.sync()


def test_archive_outage_retries(encrypted, users, monkeypatch):
    archive.initialize()
    make_record(users["admin"])
    audit.oplog("login")
    publish = archive._publish

    def failing(path, chunks, purpose):
        if path.name.startswith("oplog-"):
            raise OSError("offline")
        publish(path, chunks, purpose)

    with monkeypatch.context() as m:
        m.setattr(archive, "_publish", failing)
        with pytest.raises(OSError):
            archive.sync()
    assert archive.sync() == {"oplog": 1, "history": 2}
    assert len(list(config.AUDIT_DIR.glob("history-*"))) == 1


def test_encrypt_copy_and_rotate(users, env, monkeypatch):
    make_record(users["user"], data=b"source-data")
    for i in range(2):
        dest = env.parent / (env.name + f"-new-{i}")
        key = dest.with_suffix(".key")
        vault.generate(key)
        migration.encrypt_copy(dest, key)
        assert services.verify_integrity()["ok"]
        monkeypatch.setattr(config, "DATA_DIR", dest)
        monkeypatch.setattr(config, "FILES_DIR", dest / "files")
        monkeypatch.setattr(config, "KEY_FILE", key)
        database.connect()
        assert services.verify_integrity()["ok"]
        assert storage.verified_bytes(Record.get().current_file()) == b"source-data"
        assert not Session.select().exists()


def test_production_admin_requires_totp(app, users, monkeypatch):
    monkeypatch.setattr(config, "PRODUCTION", True)
    login(app, "admin")
    assert app.get("/admin", status=303).location.endswith("/account")


def test_reauthentication(app, users, monkeypatch):
    page = login(app, "admin")
    # 二要素認証済みセッション相当
    User.update(totp_enabled=True).where(User.id == users["admin"].id).execute()
    monkeypatch.setattr(config, "PRODUCTION", True)
    data = {"_csrf": page.forms[0]["_csrf"].value, "business_name": "new"}
    app.post("/admin/settings", data, status=403)
    assert database.get("business_name") != "new"
    app.post("/admin/settings", dict(data, _reauth="pass-word-123"), status=303)
    assert database.get("business_name") == "new"
    for _ in range(4):
        app.post("/admin/settings", data, status=403)
    assert not Session.select().exists()


def test_encrypted_export_tempfile(encrypted, users):
    rec = make_record(users["user"])
    path = Path(services.export_zip([rec]))
    try:
        assert not zipfile.is_zipfile(path)
        with path.open("rb") as f, pytest.raises(ValueError):
            list(vault.unseal(f, b"backup"))
    finally:
        path.unlink()


def test_production_login_enrolment(encrypted, users, app, monkeypatch):
    from denchobox import security

    monkeypatch.setattr(config, "PRODUCTION", True)
    login(app, "admin")
    account = app.get("/account")
    start = next(f for f in account.forms.values()
                 if "action" in f.fields and f["action"].value == "2fa_start")
    start["current"] = "pass-word-123"
    page = start.submit()
    enable = next(f for f in page.forms.values() if "secret" in f.fields)
    enable["code"] = security.totp_now(enable["secret"].value)
    enable.submit()
    assert "SQLCipher" in app.get("/admin").text
    assert "_reauth" in app.get("/admin/settings").text
    assert "_reauth" in app.get("/admin/users").text


def test_backup_wrong_target_and_no_replacement(encrypted, users, tmp_path, monkeypatch):
    rec = make_record(users["user"])
    path = backup.create_backup(tmp_path / "bk")
    with backup.checked_backup(path):
        pass
    assert Record.get_by_id(rec.id).record_no == rec.record_no
    wrong = tmp_path / "other.key"
    vault.generate(wrong)
    monkeypatch.setattr(config, "KEY_FILE", wrong)
    database.connect()
    with pytest.raises(RuntimeError):
        backup.restore_backup(path, force=True)
    assert not list(config.DATA_DIR.glob("restore_saved_*"))
    monkeypatch.setattr(config, "KEY_FILE", encrypted)
    database.connect()
    assert services.verify_integrity()["ok"]


def test_production_missing_mount(encrypted, users, monkeypatch, tmp_path):
    from denchobox import app as app_mod
    monkeypatch.setattr(config, "PRODUCTION", True)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    missing = tmp_path / "not-mounted"
    with pytest.raises(RuntimeError):
        backup.create_backup(missing)
    monkeypatch.setattr(config, "AUDIT_DIR", missing)
    with pytest.raises(RuntimeError):
        archive.sync()
    monkeypatch.setattr(config, "DATA_DIR", missing)
    monkeypatch.setattr(app_mod, "_initialized", False)
    with pytest.raises(RuntimeError):
        app_mod.create_app()
    assert not missing.exists()


def test_archive_status_and_rollback(encrypted, users, monkeypatch):
    assert not archive.status()[0]
    audit.oplog("login")
    archive.initialize()
    archive.sync()
    assert archive.status()[0]
    audit.oplog("logout")
    assert "操作ログ 1 件" in archive.status()[1]
    monkeypatch.setattr(config, "AUDIT_DIR", None)
    assert archive.status()[0]
    db.execute_sql("DROP TRIGGER oplog_no_delete")
    db.execute_sql("DELETE FROM oplog")
    assert not archive.status()[0]


def test_audit_archive_switch_detected(encrypted, tmp_path, monkeypatch):
    archive.initialize()
    audit.oplog("test")
    archive.sync()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(config, "AUDIT_DIR", other)
    archive.initialize()
    with pytest.raises(RuntimeError):
        archive.sync()
    assert not list(other.glob("oplog-*"))
