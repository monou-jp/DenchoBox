"""原本ファイルの保存。

- ファイルは変換せず、受け取ったバイト列をそのまま保存する
- 保存名は SHA-256（内容アドレス）。同じ名前で別内容を書くことは原理的に起きない
- 一度書いたファイルは読み取り専用（0o440）にし、アプリから上書き・削除する経路は
  「保存期間経過後の廃棄」だけ
"""
import hashlib
import mimetypes
import os
import re
import tempfile
from pathlib import Path
from typing import Optional, Tuple

from . import config, vault

mimetypes.add_type("message/rfc822", ".eml")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/heic", ".heic")


def files_root() -> Path:
    root = config.FILES_DIR
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def path_for(stored_name: str) -> Path:
    root = files_root()
    if not re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{64}", stored_name):
        raise ValueError("原本の保存名が不正です")
    digest = stored_name[6:]
    path = root / stored_name
    if stored_name != stored_path(digest) or path.resolve() != root.resolve() / stored_name:
        raise ValueError("原本のパスが不正です")
    return path


def stored_path(digest):
    return f"{digest[:2]}/{digest[2:4]}/{digest}"


def store_stream(fileobj) -> Tuple[str, str, int]:
    """ストリームを保存し (stored_name, sha256, size) を返す。"""
    root = files_root()
    h = hashlib.sha256()
    size = 0
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".up-")
    try:
        with os.fdopen(fd, "wb") as out:
            def incoming():
                nonlocal size
                for chunk in iter(lambda: fileobj.read(vault.BLOCK), b""):
                    size += len(chunk)
                    if size > config.MAX_UPLOAD_MB * 1024 * 1024:
                        raise ValueError(f"ファイルが大きすぎます（上限 {config.MAX_UPLOAD_MB}MB）")
                    h.update(chunk)
                    yield chunk

            if vault.enabled():
                vault.seal(incoming(), out, b"original")
            else:
                for chunk in incoming():
                    out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        digest = h.hexdigest()
        if not size:
            raise ValueError("空のファイルは登録できません")
        stored = stored_path(digest)
        dest = path_for(stored)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            if sha256_of(stored) != digest:
                raise ValueError("既存の原本の整合性を確認してください")
            os.remove(tmp)          # 同一内容が既にある（重複アップロード）
        else:
            os.replace(tmp, dest)
            try:
                os.chmod(dest, 0o440)
            except OSError:
                pass
        return stored, digest, size
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def store_bytes(data: bytes):
    import io
    return store_stream(io.BytesIO(data))


def plain_chunks(stream):
    if vault.enabled():
        yield from vault.unseal(stream, b"original")
    else:
        yield from iter(lambda: stream.read(vault.BLOCK), b"")


def digest_of(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in plain_chunks(src):
            h.update(chunk)
    return h.hexdigest()


def sha256_of(stored_name: str) -> Optional[str]:
    try:
        return digest_of(path_for(stored_name))
    except (OSError, ValueError):
        return None


def verified_bytes(version):
    """最終フレームと登録時の平文ハッシュを検証してから呼出元に渡す。"""
    if version.purged or version.stored_name != stored_path(version.sha256):
        raise ValueError("原本の情報が不正です")
    with path_for(version.stored_name).open("rb") as src:
        data = b"".join(plain_chunks(src))
    if len(data) != version.size or hashlib.sha256(data).hexdigest() != version.sha256:
        raise ValueError("原本のハッシュ不一致")
    return data


def guess_mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def remove(stored_name: str):
    """保存期間経過後の廃棄でのみ使う。"""
    p = path_for(stored_name)
    if p.exists():
        os.chmod(p, 0o640)
        p.unlink()
