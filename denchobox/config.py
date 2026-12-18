"""実行時設定（環境変数 / data/config.ini）。

画面から変える設定（事業者名・保存期間など）は DB の Setting テーブルに入る。
ここで扱うのは「サーバ管理者がファイルで決める」起動時の設定のみ。
"""
import configparser
import os
import secrets
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _env(name, default=None):
    return os.environ.get(name, default)


DATA_DIR = Path(_env("DENCHOBOX_DATA") or BASE_DIR / "data").resolve()

_ini = configparser.ConfigParser(interpolation=None)
_ini.read([BASE_DIR / "config.ini", DATA_DIR / "config.ini"], encoding="utf-8")


def _get(section, key, env, default):
    v = _env(env)
    if v is not None and (v or section not in ("storage", "custom")):
        return v
    return _ini.get(section, key, fallback=default).strip() or default


DB_URL = _get("database", "url", "DENCHOBOX_DB_URL", "")          # 空なら SQLite
FILES_DIR = Path(_get("storage", "files_dir", "DENCHOBOX_FILES", str(DATA_DIR / "files")))
CUSTOM_TEMPLATES_DIR = Path(_get("custom", "templates_dir", "DENCHOBOX_TEMPLATES", str(BASE_DIR / "custom_templates")))
PLUGINS_DIR = Path(_get("custom", "plugins_dir", "DENCHOBOX_PLUGINS", str(BASE_DIR / "plugins")))
ENABLED_PLUGINS = [p.strip() for p in _get("custom", "plugins", "DENCHOBOX_ENABLED_PLUGINS", "").split(",") if p.strip()]
DEMO_MODE = _get("app", "demo", "DENCHOBOX_DEMO", "0") in ("1", "true", "yes", "on")
BASE_PATH = _get("app", "base_path", "DENCHOBOX_BASE_PATH", "").rstrip("/")  # サブディレクトリ設置用
COOKIE_SECURE = _get("app", "cookie_secure", "DENCHOBOX_COOKIE_SECURE", "1") in ("1", "true", "yes", "on")
MAX_UPLOAD_MB = int(_get("app", "max_upload_mb", "DENCHOBOX_MAX_UPLOAD_MB", "20"))


def secret_key() -> bytes:
    """セッション署名用の鍵。data/secret.key に無ければ生成する。"""
    v = _env("DENCHOBOX_SECRET")
    if not v:
        DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        p = DATA_DIR / "secret.key"
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(32))
        v = p.read_text().strip()
    if len(v) < 32:
        raise ValueError("セッション鍵には32文字以上のランダムな値を指定してください")
    return v.encode()


SOURCE_URL = _get("app", "source_url", "DENCHOBOX_SOURCE_URL", "https://github.com/monou-jp/DenchoBox")
if BASE_PATH and not re.fullmatch(r"(/[a-zA-Z0-9_-]+)+", BASE_PATH):
    raise ValueError("base_path が不正です")
if not SOURCE_URL.startswith("https://"):
    raise ValueError("source_url には HTTPS の URL が必要です")
if not 1 <= MAX_UPLOAD_MB <= 1024:
    raise ValueError("max_upload_mb は 1〜1024 で指定してください")
FILES_DIR = FILES_DIR.resolve()
if FILES_DIR == DATA_DIR or FILES_DIR in DATA_DIR.parents or FILES_DIR in (BASE_DIR, *BASE_DIR.parents):
    raise ValueError("原本専用の保存先を指定してください")


# 本番の起動条件はサービス側から渡す。鍵の中身は設定ファイルに書かない。
PRODUCTION = _env("DENCHOBOX_PRODUCTION", "0")
if PRODUCTION not in ("0", "1"):
    raise ValueError("DENCHOBOX_PRODUCTION は 0 または 1 を指定してください")
PRODUCTION = PRODUCTION == "1"
KEY_FILE = _env("DENCHOBOX_KEY_FILE")
AUDIT_DIR = _env("DENCHOBOX_AUDIT_DIR")
