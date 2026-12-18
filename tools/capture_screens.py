"""操作マニュアル用の画面キャプチャを撮り直すスクリプト。

機能やデザインを変えたら（フォークして認証申請を目指す場合は特に）、これを実行して
docs/images/ の画像を更新し、マニュアルと実際の画面を一致させてください。

  pip install playwright && python -m playwright install chromium
  DENCHOBOX_DATA=/tmp/dbx-shots DENCHOBOX_DEMO=1 python manage.py demo-reset --yes
  DENCHOBOX_DATA=/tmp/dbx-shots DENCHOBOX_DEMO=1 DENCHOBOX_COOKIE_SECURE=0 python manage.py run --port 8765 &
  python tools/capture_screens.py http://127.0.0.1:8765
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765").rstrip("/")
OUT = Path(__file__).resolve().parent.parent / "docs" / "images"
OUT.mkdir(parents=True, exist_ok=True)
USERS = {"admin": ("demo", "demo-pass-2026"), "user": ("keiri", "keiri-pass-2026"),
         "viewer": ("zeirishi", "zeirishi-pass-2026")}


def login(page, role):
    page.context.clear_cookies()
    page.goto(BASE + "/login")
    page.fill("input[name=login]", USERS[role][0])
    page.fill("input[name=password]", USERS[role][1])
    page.locator("form:has(input[name=login]) button").click()
    page.wait_for_load_state("networkidle")


def shot(page, name, path=None, full=True, action=None):
    if path:
        page.goto(BASE + path)
        page.wait_for_load_state("networkidle")
    if action:
        action(page)
        page.wait_for_timeout(300)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("saved", name)


def first_record_id(page, status=""):
    page.goto(BASE + "/search" + (f"?status={status}" if status else ""))
    href = page.locator("table tbody tr").first.get_attribute("onclick")
    return href.split("/records/")[1].split("'")[0]


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1280, "height": 860}, locale="ja-JP")
        page.goto(BASE + "/login")
        shot(page, "01_login", full=False)

        login(page, "user")
        shot(page, "02_home", "/")
        page.goto(BASE + "/")
        page.set_input_files("input[name=files]", files=[{"name": "20261010_丹波ネットサービス株式会社_請求書_5500.pdf",
                                                          "mimeType": "application/pdf",
                                                          "buffer": open(Path(__file__).resolve().parent / "sample.pdf", "rb").read()}])
        page.check("#electronic")
        shot(page, "03_upload_selected", full=False)
        page.click("form[action$='/upload'] button.btn-primary")
        page.wait_for_load_state("networkidle")
        shot(page, "04_confirm_draft", full=False)
        shot(page, "05_inbox", "/inbox")
        page.goto(BASE + "/search")
        shot(page, "06_search_empty", full=False)
        shot(page, "07_search_combined", "/search?date_from=2026-01-01&date_to=2026-12-31&amount_from=5000&amount_to=100000&partner=株式会社")
        rid = first_record_id(page)
        shot(page, "08_record_view", f"/records/{rid}", full=False)
        shot(page, "09_record_edit", f"/records/{rid}", full=False,
             action=lambda pg: pg.click("button:has-text('訂正する')"))
        shot(page, "10_record_more", f"/records/{rid}", full=True,
             action=lambda pg: pg.click("button:has-text('取り消す')"))
        shot(page, "11_search_print", "/search/print?date_from=2026-01-01&date_to=2026-12-31")
        cid = first_record_id(page, "cancelled")
        shot(page, "12_record_cancelled", f"/records/{cid}", full=False)
        shot(page, "13_partners", "/partners")

        login(page, "viewer")
        page.goto(BASE + "/admin/history")
        vid = page.locator("table tbody a.recno").first.get_attribute("href").split("/records/")[1].split("/")[0]
        shot(page, "14_viewer_search", "/search?partner=丹波", full=False)
        shot(page, "15_record_history", f"/records/{vid}/history")
        shot(page, "16_record_print", f"/records/{vid}/print", full=False)
        shot(page, "17_monthly", "/monthly")

        login(page, "admin")
        shot(page, "20_admin_index", "/admin")
        shot(page, "21_admin_settings", "/admin/settings")
        shot(page, "22_admin_users", "/admin/users")
        shot(page, "23_admin_history", "/admin/history")
        shot(page, "24_admin_logs", "/admin/logs", full=False)
        page.goto(BASE + "/admin/integrity")
        page.click("button:has-text('今すぐチェック')")
        page.wait_for_load_state("networkidle")
        shot(page, "25_admin_integrity")
        shot(page, "26_admin_export", "/admin/export", full=False)
        shot(page, "27_admin_retention", "/admin/retention", full=False)
        shot(page, "28_admin_regulation", "/admin/documents/regulation", full=False)
        shot(page, "29_admin_import", "/admin/import", full=False)
        shot(page, "30_admin_backup", "/admin/backup", full=False)
        shot(page, "31_account_2fa", "/account", full=False)
        shot(page, "32_help", "/help")

        m = b.new_page(viewport={"width": 390, "height": 844}, locale="ja-JP", is_mobile=True, device_scale_factor=2)
        m.goto(BASE + "/login")
        m.fill("input[name=login]", "keiri"); m.fill("input[name=password]", "keiri-pass-2026")
        m.click("form button"); m.wait_for_load_state("networkidle")
        shot(m, "40_mobile_home", "/", full=False)
        shot(m, "41_mobile_search", "/search?partner=株式会社", full=False)
        b.close()


if __name__ == "__main__":
    main()
