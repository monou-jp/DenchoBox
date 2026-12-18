import io
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from denchobox import config, database, hooks
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "FILES_DIR", tmp_path / "files")
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "DB_URL", "")
    monkeypatch.setattr(config, "DEMO_MODE", False)
    monkeypatch.setattr(config, "BASE_PATH", "")
    monkeypatch.setattr(config, "ENABLED_PLUGINS", [])
    monkeypatch.setattr(config, "CUSTOM_TEMPLATES_DIR", tmp_path / "templates")
    monkeypatch.delenv("DENCHOBOX_SECRET", raising=False)
    monkeypatch.setattr(config, "PRODUCTION", False)
    monkeypatch.setattr(config, "KEY_FILE", None)
    monkeypatch.setattr(config, "AUDIT_DIR", None)
    hooks.reset()
    database.connect("")
    database.create_tables()
    yield tmp_path
    from denchobox.models import db
    db.close()


@pytest.fixture()
def users(env):
    from denchobox import security
    from denchobox.models import User
    mk = lambda login, role: User.create(login=login, name=login, role=role,
                                         password_hash=security.hash_password("pass-word-123"))
    from denchobox import database
    database.put("setup_done", "1")
    database.put("business_name", "テスト商店")
    return {"admin": mk("admin", "admin"), "user": mk("keiri", "user"), "viewer": mk("zei", "viewer")}


def make_record(user, name="20260905_株式会社テスト_請求書_33000.pdf", data=b"%PDF-1.4 test", confirm=True, **fields):
    from denchobox import services
    rec = services.upload(io.BytesIO(data), name, user, electronic_confirmed=True)
    if confirm:
        base = {"txn_date": "2026-09-05", "amount": "33000", "partner_name": "株式会社テスト",
                "doc_type": "請求書", "direction": "received"}
        base.update(fields)
        services.confirm(rec, base, user)
    return rec


@pytest.fixture()
def app(env):
    import webtest
    from denchobox import app as app_mod
    app_mod._initialized = False
    from denchobox import database
    a = app_mod.create_app()
    database.connect("")  # create_app が閉じた接続を再度つなぐ（テスト用DB）
    return webtest.TestApp(a, extra_environ={"REMOTE_ADDR": "127.0.0.1"})


def login(app, login_id, pw="pass-word-123"):
    r = app.get("/login")
    f = r.forms[0]
    f["login"] = login_id
    f["password"] = pw
    return f.submit().maybe_follow()
