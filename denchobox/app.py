"""アプリの組み立て。WSGI サーバ・CGI・開発用サーバから共通で使う。"""
import logging

from . import config, database, hooks
from .web import app

_initialized = False


def create_app(initialize=False):
    global _initialized
    if not _initialized:
        logging.basicConfig(level=logging.INFO)
        dbfile = config.DATA_DIR / "denchobox.sqlite3"
        if config.PRODUCTION and not initialize and not dbfile.is_file():
            raise RuntimeError("本番DBが見つかりません。マウントと保存先を確認し、新規導入時のみ init を実行してください")
        conn = database.connect()
        if config.PRODUCTION and not initialize:
            if database.check_sqlite(conn.connection()):
                raise RuntimeError("本番DBの整合性に問題があります。verify で確認してください")
        else:
            database.create_tables()
        if database.get_bool("demo_seeded") and not config.DEMO_MODE:
            raise RuntimeError("デモデータを本番モードでは使用できません。保存先を確認してください")
        from . import routes_admin, routes_auth, routes_records  # noqa: F401  ルート登録
        hooks.load_plugins(config.PLUGINS_DIR, config.ENABLED_PLUGINS)
        hooks.call("register_routes", app)
        _initialized = True
        from .models import db
        if not db.is_closed():
            db.close()
    return app
