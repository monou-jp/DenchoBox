"""画面・権限のテスト。"""
from conftest import login, make_record


def test_setup_wizard_flow(app):
    r = app.get("/").follow()
    assert "初期設定" in r.text
    f = r.forms[0]
    f["business_name"] = "テスト商店"; f["login"] = "boss"; f["password"] = "abcde12345"; f["password2"] = "abcde12345"
    r = f.submit().follow()
    assert "保存期間" in r.text
    r = r.forms[0].submit().follow()
    r = r.forms[0].submit().follow()
    r = r.forms[0].submit().follow()
    assert "入れる" in r.text


def test_login_and_upload_confirm(app, users):
    r = login(app, "keiri")
    assert "電子取引データを入れる" in r.text
    form = [x for x in r.forms.values() if x.action.endswith("/upload")][0]
    r = app.post("/upload", {"electronic": "1", "_csrf": form["_csrf"].value},
                 upload_files=[("files", "20260905_株式会社テスト_請求書_33000.pdf", b"%PDF-1.4 x")]).follow()
    assert "取引情報を確認して確定" in r.text
    cf = [x for x in r.forms.values() if "/save" in x.action][0]
    cf["txn_date"] = "2026-09-05"; cf["amount"] = "33000"; cf["partner_name"] = "株式会社テスト"
    r = cf.submit("action", value="confirm").follow()
    assert "確定しました" in r.text or "保存中" in r.text


def test_csrf_required(app, users):
    login(app, "keiri")
    rec = make_record(users["user"])
    app.post(f"/records/{rec.id}/cancel", {"reason": "x"}, status=403)


def test_viewer_cannot_edit_but_can_see_history(app, users):
    rec = make_record(users["user"])
    login(app, "zei")
    r = app.get(f"/records/{rec.id}")
    assert "訂正する" not in r.text
    app.get(f"/records/{rec.id}/history", status=200)
    app.get("/admin", status=403)
    app.get("/upload", status=405)


def test_user_cannot_see_audit(app, users):
    rec = make_record(users["user"])
    login(app, "keiri")
    app.get(f"/records/{rec.id}/history", status=403)
    app.get("/admin/logs", status=403)
    r = app.get(f"/records/{rec.id}")
    assert "SHA-256" not in r.text          # 日常画面に監査情報は出さない


def test_admin_pages_render(app, users):
    make_record(users["user"])
    login(app, "admin")
    for p in ["/admin", "/admin/users", "/admin/settings", "/admin/logs", "/admin/history", "/admin/integrity",
              "/admin/export", "/admin/import", "/admin/retention", "/admin/backup",
              "/admin/documents/regulation", "/admin/documents/overview", "/search", "/search/print",
              "/monthly", "/partners", "/help", "/account", "/inbox"]:
        assert app.get(p).status_int == 200, p
    r = app.get("/admin/documents/regulation")
    assert "テスト商店" in r.text and "訂正及び削除の防止" in r.text


def test_search_export(app, users):
    make_record(users["user"])
    login(app, "zei")
    r = app.get("/search/export.zip", {"partner": "テスト"})
    assert r.content_type == "application/zip"
    r = app.get("/search/export.csv")
    assert "株式会社テスト" in r.body.decode("utf-8-sig")


def test_oplog_records_login_and_download(app, users):
    from denchobox.models import OpLog
    rec = make_record(users["user"])
    login(app, "zei")
    app.get(f"/records/{rec.id}/file/1")
    acts = [o.action for o in OpLog.select()]
    assert "login" in acts and "file.download" in acts


def test_login_lockout(app, users):
    for _ in range(5):
        r = app.get("/login"); f = r.forms[0]; f["login"] = "keiri"; f["password"] = "wrong"; f.submit()
    r = login(app, "keiri")
    assert "ロック" in r.text


def test_demo_quick_login(app, monkeypatch):
    import denchobox.config
    import denchobox.web
    monkeypatch.setattr(denchobox.config, "DEMO_MODE", True)
    from denchobox import demo
    demo.seed(n_months=0)

    r = app.get("/login")
    assert "デモアカウント(クリックでログイン)" in r.text
    assert "佐藤 美咲" in r.text
    assert "木下 健" in r.text

    # ワンクリックログイン（demo_login送信）
    r = app.post("/login", {"demo_login": "sato", "_csrf": r.forms[0]["_csrf"].value}).follow()
    assert "佐藤 美咲" in r.text

    # 管理者アカウントでワンクリックログイン
    r.forms[0].submit()
    r = app.get("/login")
    r = app.post("/login", {"demo_login": "kinoshita", "_csrf": r.forms[0]["_csrf"].value}).follow()
    assert "木下 健" in r.text
    # 管理者権限があるか
    assert app.get("/admin").status_int == 200
