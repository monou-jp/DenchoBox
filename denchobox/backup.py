"""SQLite のスナップショットと参照中の原本だけを保存する。"""
import datetime as dt
import os
import shutil
import tempfile
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

from peewee import SqliteDatabase

from . import config, database, services, storage, vault
from .models import FileVersion, db


def _files(conn):
    return dict(conn.execute("SELECT stored_name, sha256 FROM fileversion WHERE NOT purged"))


def create_backup(dest_dir=None):
    if not services.verify_integrity(check_files=False)["ok"]:
        raise ValueError("履歴・操作ログの不整合のためバックアップを中止しました")
    dest = Path(dest_dir or tempfile.gettempdir())
    if config.PRODUCTION and dest_dir and not dest.is_dir():
        raise RuntimeError("バックアップ先が存在しません。マウントと保存先を確認してください")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    fd, path = tempfile.mkstemp(dir=dest, prefix=f"denchobox_backup_{stamp}_", suffix=".part")
    out = Path(path).with_suffix(".dbx" if vault.enabled() else ".zip")
    try:
        with vault.archive_output(fd, b"backup") as stream, tempfile.TemporaryDirectory() as td, \
                zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
            manifest = [f"DenchoBox backup {stamp}"]
            if isinstance(db.obj, SqliteDatabase):
                snap = Path(td) / "denchobox.sqlite3"
                with closing(database.sqlite_connection(snap)) as dst:
                    db.connection().backup(dst)
                    dst.execute("DELETE FROM session")
                    dst.commit()
                    dst.execute("PRAGMA journal_mode=DELETE")
                    if database.check_sqlite(dst):
                        raise ValueError("バックアップ対象のDB構造に異常があります")
                    files = _files(dst)
                    for table in ("record", "fileversion"):
                        count = dst.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        manifest.append(f"{table}: {count}")
                    for table in ("history", "oplog"):
                        tail = dst.execute(f"SELECT seq, hash FROM {table} ORDER BY seq DESC LIMIT 1").fetchone()
                        manifest.append(f"{table}: {tail}")
                z.write(snap, "denchobox.sqlite3")
            else:
                files = dict(FileVersion.select(FileVersion.stored_name, FileVersion.sha256)
                             .where(FileVersion.purged == False).tuples())
                manifest.append("FILES ONLY - database requires pg_dump")
            for name, digest in files.items():
                if storage.stored_path(digest) != name:
                    raise ValueError("保存名の不一致")
                source = storage.path_for(name)
                if storage.digest_of(source) != digest:
                    raise ValueError("原本のハッシュ不一致")
                z.write(source, "files/" + name, compress_type=zipfile.ZIP_STORED)
            z.writestr("MANIFEST.txt", "\n".join(manifest + [f"files: {len(files)}"]))
        os.replace(path, out)
        return str(out)
    finally:
        Path(path).unlink(missing_ok=True)


def _stage(zip_path, stage):
    """信頼済みのバックアップを検査。ZIP 内の任意のパスを展開しない。"""
    with zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())
        if len(names) != len(z.infolist()) or "denchobox.sqlite3" not in names:
            raise ValueError("SQLite バックアップ形式ではありません")
        snap = stage / "denchobox.sqlite3"
        with z.open("denchobox.sqlite3") as src, snap.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        with closing(database.sqlite_connection(snap)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            if database.check_sqlite(conn):
                raise ValueError("データベースが破損しています")
            for table in ("history", "oplog", "record", "user", "setting"):
                conn.execute(f"SELECT * FROM {table} LIMIT 0")
            files = _files(conn)
            conn.execute("DELETE FROM session")
            conn.commit()
        # restore は停止中の CLI 専用。検査終了後は元の接続設定に戻す。
        original = db.obj
        staged = database.ProtectedSQLite(str(snap), pragmas={"trusted_schema": 0, "query_only": 1})
        try:
            db.initialize(staged)
            if not services.verify_integrity(check_files=False)["ok"]:
                raise ValueError("復元候補の監査ログ・取引履歴に不整合があります")
        finally:
            if not staged.is_closed():
                staged.close()
            db.initialize(original)
        if names != {"denchobox.sqlite3", "MANIFEST.txt"} | {"files/" + n for n in files}:
            raise ValueError("原本の不足または想定外の項目があります")
        (stage / "files").mkdir()
        for name, digest in files.items():
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest) or name != storage.stored_path(digest):
                raise ValueError("保存名が不正です")
            path = stage / "files" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open("files/" + name) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            if storage.digest_of(path) != digest:
                raise ValueError("原本のハッシュ不一致")


def restore_backup(zip_path, force=False):
    data = config.DATA_DIR
    if config.DB_URL or config.FILES_DIR != data / "files" or config.FILES_DIR.is_symlink():
        raise RuntimeError("復元先には標準の SQLite と files/ を使用してください")
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not db.is_closed():
        db.close()
    existing = data / "denchobox.sqlite3"
    if existing.exists() and not vault.enabled():
        with existing.open("rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                raise RuntimeError("暗号化DBの可能性があります。保存用鍵を確認してください")
    targets = [data / name for name in ("denchobox.sqlite3", "denchobox.sqlite3-wal",
                                        "denchobox.sqlite3-shm", "denchobox.sqlite3-journal", "files")]
    if any(p.exists() for p in targets) and not force:
        raise RuntimeError("既存データがあります。--force を付けると退避してから復元します。")
    if vault.enabled() and existing.exists():
        # 別の鍵のDBを誤って退避・置換しない。破損時は空の新規保存先で復旧する。
        with closing(database.sqlite_connection(existing)) as conn:
            conn.execute("SELECT count(*) FROM setting").fetchone()
    with checked_backup(zip_path, data) as stage:
        saved = Path(tempfile.mkdtemp(dir=data, prefix="restore_saved_"))
        moves = []
        try:
            for p in targets:
                if p.exists():
                    target = saved / p.name
                    p.rename(target)
                    moves.append((target, p))
            for p in (stage / "denchobox.sqlite3", stage / "files"):
                target = data / p.name
                p.rename(target)
                moves.append((target, p))
            for p in (data / "files").glob("*/*/*"):
                os.chmod(p, 0o440)
        except Exception:
            for src, dst in reversed(moves):
                src.rename(dst)
            raise
    return saved


@contextmanager
def checked_backup(zip_path, data=None):
    """CLI の復元前検査と、既存DBに触れない単独の検査に共用する。"""
    with tempfile.TemporaryDirectory(dir=data) as td:
        stage = Path(td)
        if vault.enabled():
            inner = stage / "encrypted-contents.zip"
            with open(zip_path, "rb") as src, inner.open("xb") as dst:
                for chunk in vault.unseal(src, b"backup"):
                    dst.write(chunk)
            zip_path = inner
        _stage(zip_path, stage)
        yield stage
