"""登録番号（インボイス）の確認を外部サービスとつなぐプラグインのひな形。

DenchoBox 本体は外部 API に依存しない方針のため、登録番号は「形式とチェックディジット」だけを確認します。
国税庁の適格請求書発行事業者公表システム Web-API や、門王の「Tチェック」と連携して
「実在する登録番号か・名称が一致するか」まで確認したい場合は、このプラグインを実装します。

有効化: data/config.ini の [custom] plugins = tcheck_link
"""
from denchobox import hooks


@hooks.on("check_invoice_no")
def check(invoice_no: str):
    # 例: Web-API を呼び出して {"ok": True, "name": "株式会社〇〇", "checked_at": ...} を返す
    return None


@hooks.on("nav_items")
def add_menu(items, user):
    # メニューに外部ツールへのリンクを追加する例
    # items.append(("Tチェック", "https://monou.jp/..."))
    pass
