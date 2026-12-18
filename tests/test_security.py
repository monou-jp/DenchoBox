import io
import zipfile

import pytest

from conftest import login, make_record
from denchobox import audit, backup, config, database, security, services, storage
from denchobox.models import FileVersion, OpLog, Record, Session, User, db


def csrf(page):
    return page.forms[0]["_csrf"].value


def test_production_setup_requires_cli(app, monkeypatch):
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    app.get("/setup", status=403)
    app.post("/setup", {}, status=403)
    assert not User.select().exists()


def test_login_logout_csrf_and_cookie(app, users, monkeypatch):
    app.post("/login", {"login": "admin", "password": "pass-word-123"}, status=403)
    page = login(app, "admin")
    assert "no-store" in page.headers["Cache-Control"]
    app.get("/logout", status=405)
    app.post("/logout", {}, status=403)
    app.post("/logout", {"_csrf": csrf(page)})
    assert not Session.select().exists()
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    assert "Secure" in app.get("/login", extra_environ={"HTTP_COOKIE": ""}).headers["Set-Cookie"]


def test_demo_cannot_impersonate_real_account(app, users, monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    app.post("/login", {"_csrf": csrf(app.get("/login")), "demo_login": "admin"})
    assert not Session.select().exists()


def test_password_and_role_revoke_sessions(app, users):
    page = login(app, "keiri")
    old = Session.get().token_hash
    app.post("/account", {"_csrf": csrf(page), "action": "password", "current": "pass-word-123",
                          "password": "new-password1", "password2": "new-password1"})
    assert not Session.select().where(Session.token_hash == old).exists()
    app.reset()
    page = login(app, "admin")
    data = {"_csrf": csrf(page), "id": users["user"].id, "active": "1", "role": "invalid"}
    app.post("/admin/users", data)
    assert User.get_by_id(users["user"].id).role == "user"
    app.post("/admin/users", dict(data, role="viewer"))
    assert not Session.select().where(Session.user == users["user"]).exists()


def test_totp_enrolment_replay_and_lock(app, users):
    page = login(app, "admin")
    start = app.post("/account", {"_csrf": csrf(page), "action": "2fa_start"})
    assert "q.addData(\"otpauth://" in start.text
    form = next(f for f in start.forms.values() if "secret" in f.fields)
    code = security.totp_now(form["secret"].value)
    form["code"] = code
    form.submit()
    assert User.get_by_id(users["admin"].id).totp_enabled
    app.reset()
    pending = login(app, "admin")
    for _ in range(5):
        r = app.post("/login/2fa", {"_csrf": csrf(pending), "code": code})
        assert "確認コードが違います" in r.text
    assert User.get_by_id(users["admin"].id).locked_until
    assert not Session.select().where(Session.pending_2fa == True).exists()


def test_export_visibility_and_csv(app, users):
    rec = make_record(users["user"], partner_name="=1+1")
    services.update(rec, {"amount": 100}, users["admin"], "機密の訂正理由")
    login(app, "keiri")
    with zipfile.ZipFile(io.BytesIO(app.get("/search/export.zip").body)) as z:
        assert "訂正削除履歴.csv" not in z.namelist()
        assert "原本ハッシュ一覧.csv" not in z.namelist()
        assert "'=1+1" in z.read("取引情報一覧.csv").decode()
    assert "SHA-256" not in app.get(f"/records/{rec.id}/print").text


def test_draft_hidden_from_viewer(app, users):
    rec = make_record(users["user"], confirm=False)
    services.cancel(rec, users["user"], "非公開の未確定")
    login(app, "zei")
    app.get(f"/records/{rec.id}/file/1", status=404)
    assert rec.record_no not in app.get("/admin/history?all=1").text
    assert rec.record_no not in app.get("/search?status=all").text


def test_file_integrity_and_limits(app, users):
    rec = make_record(users["user"])
    for data, name in [(b"", "empty.pdf"), (b"bad", "bad.exe")]:
        with pytest.raises(services.ServiceError):
            services.replace_file(rec, io.BytesIO(data), name, users["user"], "test")
    path = storage.path_for(rec.current_file().stored_name)
    path.chmod(0o600)
    path.write_bytes(b"changed")
    login(app, "keiri")
    app.get(f"/records/{rec.id}/file/1", status=409)
    app.get("/search/export.zip", status=409)
    assert OpLog.select().where(OpLog.action == "file.integrity_failed").exists()


def test_checkpoint_detects_truncation(users):
    make_record(users["user"])
    audit.oplog("first")
    audit.oplog("second")
    saved = audit.checkpoint(services.verify_integrity())
    audit.oplog("third")
    assert services.verify_integrity(checkpoint=saved)["ok"]
    db.execute_sql("DROP TRIGGER oplog_no_delete")
    db.execute_sql("DELETE FROM oplog WHERE seq > 1")
    db.execute_sql("CREATE TRIGGER oplog_no_delete BEFORE DELETE ON oplog BEGIN SELECT RAISE(ABORT, 'oplog is append-only'); END;")
    assert services.verify_integrity()["ok"]
    assert audit.verify_oplog()[1] == []
    assert not services.verify_integrity(checkpoint=saved)["ok"]


def test_old_version_and_purge_flag_tampering(users):
    rec = make_record(users["user"])
    services.replace_file(rec, io.BytesIO(b"new"), "new.pdf", users["user"], "更新")
    assert services.verify_integrity()["ok"]
    FileVersion.update(purged=True).where(FileVersion.version == 1).execute()
    assert not services.verify_integrity(check_files=False)["ok"]


def test_purge_separation_and_shared_file(users):
    old = make_record(users["user"], txn_date="2000-01-01")
    other = make_record(users["user"])
    req = services.request_purge(old, users["admin"], "期限経過")
    with pytest.raises(services.ServiceError):
        services.approve_purge(req, users["admin"])
    approver = User.create(role="admin", name="second", login="second", password_hash="disabled")
    services.approve_purge(req, approver)
    with pytest.raises(services.ServiceError):
        services.approve_purge(req, approver)
    assert storage.path_for(other.current_file().stored_name).exists()
    assert services.verify_integrity()["ok"]


def test_backup_restore_and_rejection(app, users, tmp_path):
    rec = make_record(users["user"])
    page = login(app, "admin")
    (config.FILES_DIR / "private.key").write_bytes(b"unrelated")
    app.post("/admin/backup", {"_csrf": csrf(page)}, status=403)
    response = app.post("/admin/backup", {"_csrf": csrf(page), "password": "pass-word-123"})
    assert "no-store" in response.headers["Cache-Control"]
    good = tmp_path / "good.zip"
    good.write_bytes(response.body)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(bad, "w") as dst:
        assert "files/private.key" not in src.namelist()
        for name in src.namelist():
            dst.writestr(name, src.read(name) if not name.startswith("files/") else b"bad")
    with pytest.raises(ValueError):
        backup.restore_backup(bad, force=True)
    assert Record.get_by_id(rec.id)
    assert Session.select().exists()
    saved = backup.restore_backup(good, force=True)
    assert (saved / "files/private.key").exists()
    assert not Session.select().exists()
    assert services.verify_integrity()["ok"]


def test_settings_invalid_no_partial_update(app, users):
    page = login(app, "admin")
    app.post("/admin/settings", {"_csrf": csrf(page), "business_name": "変更", "session_minutes": "0"}, status=400)
    assert database.get("business_name") == "テスト商店"


def test_stale_editor_cannot_overwrite(app, users):
    rec = make_record(users["user"])
    login(app, "keiri")
    page = app.get(f"/records/{rec.id}")
    form = next(f for f in page.forms.values() if f.action.endswith("/save"))
    services.update(rec, {"amount": 777}, users["admin"], "先に保存")
    form.submit(status=409)
    assert Record.get_by_id(rec.id).amount == 777
    assert OpLog.get_or_none(OpLog.action == "record.conflict") is not None


def test_purge_invalidated_after_change(users):
    rec = make_record(users["user"], txn_date="2000-01-01")
    req = services.request_purge(rec, users["user"], "期限経過")
    services.update(rec, {"amount": 777}, users["admin"], "訂正")
    with pytest.raises(services.ServiceError):
        services.approve_purge(req, users["admin"])
    assert storage.path_for(rec.current_file().stored_name).exists()


def test_missing_trigger_is_detected(users):
    db.execute_sql("DROP TRIGGER history_no_delete")
    assert not services.verify_integrity()["ok"]


def test_no_deadline_shortening(users):
    rec = make_record(users["user"])
    before = rec.retention_until
    services.update(rec, {"txn_date": "2000-01-01"}, users["admin"], "日付の訂正")
    assert rec.retention_until == before
    assert services.verify_integrity()["ok"]


def test_rejected_settings_and_demo_forms(app, users, monkeypatch):
    page = login(app, "admin")
    monkeypatch.setattr(config, "DEMO_MODE", True)
    for url, action in [("/account", "2fa_enable"), ("/admin/settings", ""),
                        ("/admin/users", ""), ("/admin/backup", "")]:
        app.post(url, {"_csrf": csrf(page), "action": action}, status=403)


def test_no_draft_on_failed_import(users):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("index.csv", "ファイル名,取引年月日,取引先,取引金額\na.pdf,20260101,テスト,\n")
        archive.writestr("a.pdf", b"example")
    result = services.import_zip(buf, users["admin"])
    assert len(result["errors"]) == 1
    assert not Record.select().exists()


def test_untrusted_forwarding_header(app, users):
    app.extra_environ["HTTP_X_FORWARDED_FOR"] = "192.0.2.1"
    login(app, "keiri")
    assert OpLog.get(OpLog.action == "login").ip == "127.0.0.1"
