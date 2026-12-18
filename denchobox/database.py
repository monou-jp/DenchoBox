"""DB 接続と初期化、画面から変更できる設定値の読み書き。"""
import json
from typing import Optional

from peewee import SqliteDatabase

from . import config, vault
from .models import ALL_MODELS, APPEND_ONLY_SQL, Setting, db

DEFAULT_SETTINGS = {
    "business_name": "",
    "representative": "",
    "entity_type": "individual",          # individual（個人事業主）/ corporation（法人）
    "fiscal_year_end_month": "12",        # 法人の決算月
    "retention_years": "7",               # 原則7年（欠損金がある法人等は10年）
    "no_edit_mode": "0",                  # 1 = 確定後は訂正・取り消しできないモード
    "correction_reasons": "入力ミスの訂正\n取引先からの訂正依頼\n金額の確定（見積→請求）\n重複登録の取り消し\n誤って登録した書類の取り消し",
    "doc_types": "請求書\n領収書\n見積書\n注文書\n納品書\n契約書\nカード・口座明細\nその他",
    "require_2fa_admin": "0",
    "session_minutes": "120",
    "allowed_ext": "pdf,png,jpg,jpeg,gif,webp,heic,csv,tsv,txt,xml,json,xlsx,xls,docx,doc,html,htm,eml,zip",
    "sales_under_50m": "0",               # 基準期間の売上高5,000万円以下（検索要件の一部緩和の参考表示用）
    "setup_done": "0",
    "next_record_seq": "1",
}


def sqlite_connection(path, master=None, **kwargs):
    if not vault.enabled() and master is None:
        import sqlite3
        return sqlite3.connect(str(path), **kwargs)
    import sqlcipher3
    conn = sqlcipher3.connect(str(path), **kwargs)
    try:
        key = vault.derive(b"database", master).hex()
        conn.execute(f"""PRAGMA key = "x'{key}'" """)
        if not conn.execute("PRAGMA cipher_version").fetchone():
            raise RuntimeError("SQLCipher を利用できません")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return conn
    except Exception:
        conn.close()
        raise RuntimeError("暗号化DBを開けません。鍵と保存先を確認してください") from None


class ProtectedSQLite(SqliteDatabase):
    def _connect(self):
        conn = sqlite_connection(self.database, timeout=self._timeout, isolation_level=None)
        try:
            self._add_conn_hooks(conn)
            return conn
        except Exception:
            conn.close()
            raise


def connect(url: Optional[str] = None):
    url = url if url is not None else config.DB_URL
    vault.configure(url)
    if url:
        from playhouse.db_url import connect as url_connect
        database = url_connect(url)
    else:
        config.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        database = ProtectedSQLite(str(config.DATA_DIR / "denchobox.sqlite3"),
                                  pragmas={"journal_mode": "wal", "foreign_keys": 1,
                                           "busy_timeout": 5000, "synchronous": "full"})
    if db.obj is not None and not db.is_closed():
        db.close()
    db.initialize(database)
    return database


def create_tables():
    db.create_tables(ALL_MODELS, safe=True)
    if isinstance(db.obj, SqliteDatabase):
        db.connection().executescript(APPEND_ONLY_SQL)
    for k, v in DEFAULT_SETTINGS.items():
        Setting.get_or_create(key=k, defaults={"value": v})


def get(key, default=None):
    s = Setting.get_or_none(Setting.key == key)
    if s is None:
        return DEFAULT_SETTINGS.get(key, default)
    return s.value


def get_bool(key):
    return get(key, "0") in ("1", "true", "on", "yes")


def get_lines(key):
    return [x.strip() for x in (get(key) or "").splitlines() if x.strip()]


def put(key, value):
    if isinstance(value, bool):
        value = "1" if value else "0"
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    Setting.insert(key=key, value=str(value)).on_conflict(
        conflict_target=[Setting.key], update={Setting.value: str(value)}).execute()


def check_sqlite(conn):
    """テーブル構造の破損、外部キー違反、保護トリガの削除・差し替えを検出する。"""
    problems = []
    if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
        problems.append("SQLite の quick_check が失敗しました")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        problems.append("外部キーの整合性に問題があります")
    query = "SELECT name, sql FROM sqlite_master WHERE type='trigger'"
    actual = dict(conn.execute(query))
    for statement in APPEND_ONLY_SQL.strip().split("END;"):
        if not statement.strip():
            continue
        expected = statement.strip().replace("IF NOT EXISTS ", "") + " END"
        name = expected.split()[2]
        if actual.get(name, "").split() != expected.split():
            problems.append(f"保護トリガ {name} が存在しないか、内容が変更されています")
    return problems
