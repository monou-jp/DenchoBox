"""停止中の標準SQLite環境から、新しい暗号化環境へのコピー・鍵ローテーション。"""
import os
from pathlib import Path
import tempfile
from contextlib import closing

from . import audit, config, database, services, storage, vault
from .models import db, FileVersion


def encrypt_copy(destination: Path, new_key):
    import sqlcipher3
    if config.DB_URL or not (config.DATA_DIR / "denchobox.sqlite3").is_file():
        raise RuntimeError("移行元には既存の標準SQLite DBが必要です")
    destination = destination.resolve()
    if destination.exists() or any(destination.is_relative_to(p) for p in (
            config.DATA_DIR, config.FILES_DIR, config.BASE_DIR / "denchobox" / "static")):
        raise RuntimeError("既存環境・公開領域の外に新規の保存先を指定してください")
    master = vault.load(new_key)
    database.connect()
    old_data, old_files, old_key = config.DATA_DIR, config.FILES_DIR, config.KEY_FILE
    if old_key and master == vault.load(old_key):
        raise ValueError("新しい保存用鍵を指定してください")
    db.connect()
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp)
        try:
            # 異なる鍵へのコピーと平文からの移行には sqlcipher_export を使う。
            source = old_data / "denchobox.sqlite3"
            target = stage / "denchobox.sqlite3"
            with closing(sqlcipher3.connect(str(source), isolation_level=None)) as conn:
                if vault.enabled():
                    key = vault.derive(b"database").hex()
                    conn.execute(f"""PRAGMA key = "x'{key}'" """)
                conn.execute("PRAGMA temp_store=MEMORY")
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("ATTACH DATABASE ? AS protected KEY ?",
                             (str(target), "x'" + vault.derive(b"database", master).hex() + "'"))
                conn.execute("BEGIN IMMEDIATE")
                if not services.verify_integrity()["ok"]:
                    raise RuntimeError("移行元の整合性に問題があります")
                conn.execute("SELECT sqlcipher_export('protected')").fetchall()
                conn.execute("DELETE FROM protected.session")
                for name, digest in FileVersion.select(FileVersion.stored_name, FileVersion.sha256).where(
                        FileVersion.purged == False).distinct().tuples():
                    source_file = storage.path_for(name)
                    if name != storage.stored_path(digest):
                        raise RuntimeError("原本の保存名が不正です")
                    out = stage / "files" / name
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with source_file.open("rb") as src, out.open("xb") as dst:
                        vault.seal(storage.plain_chunks(src), dst, b"original", master)
                        dst.flush()
                        os.fsync(dst.fileno())
                    os.chmod(out, 0o440)
                conn.execute("COMMIT")
            config.DATA_DIR, config.FILES_DIR, config.KEY_FILE = stage, stage / "files", new_key
            database.connect()
            if not services.verify_integrity()["ok"]:
                raise RuntimeError("暗号化コピーの検証に失敗しました")
            audit.oplog("cli.encrypt_copy")
            db.close()
            stage.rename(destination)
        finally:
            if not db.is_closed():
                db.close()
            config.DATA_DIR, config.FILES_DIR, config.KEY_FILE = old_data, old_files, old_key
            database.connect()
