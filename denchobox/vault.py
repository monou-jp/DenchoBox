"""保存用の鍵と libsodium secretstream のファイル形式。"""
from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import stat
import struct

from . import config

BLOCK = 256 * 1024
MAGIC = b"DBX\x01"
_key = None


def _location(filename):
    path = Path(filename)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("鍵には絶対パスで通常ファイルを指定してください")
    path = path.resolve()
    if any(path.is_relative_to(d) for d in (
            config.DATA_DIR, config.FILES_DIR, config.BASE_DIR / "denchobox" / "static")):
        raise ValueError("鍵はデータと公開領域の外で管理してください")
    return path


def generate(filename):
    path = _location(filename)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(secrets.token_hex(32).encode("ascii") + b"\n")
        f.flush()
        os.fsync(f.fileno())


def load(filename):
    path = _location(filename)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or (os.name != "nt" and info.st_mode & 0o077):
        raise ValueError("鍵は所有者だけが読み取れる通常ファイルにしてください")
    with path.open("rb") as f:
        raw = f.read(128)
    if not re.fullmatch(rb"[A-Fa-f0-9]{64}\r?\n?", raw):
        raise ValueError("保存用鍵の形式が不正です")
    return bytes.fromhex(raw.decode("ascii"))


def configure(url):
    global _key
    if config.PRODUCTION and (not config.KEY_FILE or config.DEMO_MODE or not config.COOKIE_SECURE):
        raise RuntimeError("本番には保存用鍵、Secure Cookie、デモ無効化が必要です")
    if config.KEY_FILE and url:
        raise RuntimeError("アプリの暗号化には標準の SQLite 構成を使用してください")
    if config.KEY_FILE:
        import nacl.bindings  # noqa: F401
        import sqlcipher3  # noqa: F401
    _key = load(config.KEY_FILE) if config.KEY_FILE else None


def enabled():
    return _key is not None


def derive(purpose, master=None):
    key = _key if master is None else master
    if key is None:
        raise RuntimeError("保存用鍵が設定されていません")
    return hmac.digest(key, b"DenchoBox/v1/" + purpose, hashlib.sha256)


class _Writer:
    """ZIP出力など、シーク不要な書き込みを直接暗号化する。"""
    def __init__(self, stream, purpose, master):
        from nacl import bindings as sodium
        self.stream = stream
        self.state = sodium.crypto_secretstream_xchacha20poly1305_state()
        header = sodium.crypto_secretstream_xchacha20poly1305_init_push(self.state, derive(purpose, master))
        stream.write(MAGIC + header)

    def _frame(self, data, tag):
        from nacl import bindings as sodium
        ciphertext = sodium.crypto_secretstream_xchacha20poly1305_push(self.state, data, tag=tag)
        self.stream.write(struct.pack(">I", len(ciphertext)))
        self.stream.write(ciphertext)

    def write(self, data):
        from nacl import bindings as sodium
        for i in range(0, len(data), BLOCK):
            self._frame(bytes(data[i:i + BLOCK]), sodium.crypto_secretstream_xchacha20poly1305_TAG_MESSAGE)
        return len(data)

    def flush(self):
        self.stream.flush()

    def finish(self):
        from nacl import bindings as sodium
        self._frame(b"", sodium.crypto_secretstream_xchacha20poly1305_TAG_FINAL)


def seal(chunks, stream, purpose, master=None):
    writer = _Writer(stream, purpose, master)
    for chunk in chunks:
        writer.write(chunk)
    writer.finish()


@contextmanager
def archive_output(fd, purpose):
    with os.fdopen(fd, "wb") as raw:
        if enabled():
            writer = _Writer(raw, purpose, None)
            yield writer
            writer.finish()
        else:
            yield raw
        raw.flush()
        os.fsync(raw.fileno())


def unseal(stream, purpose, master=None):
    from nacl import bindings as sodium
    from nacl.exceptions import CryptoError
    state = sodium.crypto_secretstream_xchacha20poly1305_state()

    def read_exact(n):
        buf = stream.read(n)
        if len(buf) != n:
            raise ValueError("暗号化ファイルが途中で切れています")
        return buf

    if read_exact(len(MAGIC)) != MAGIC:
        raise ValueError("暗号化ファイルの形式が不正です")
    header = read_exact(sodium.crypto_secretstream_xchacha20poly1305_HEADERBYTES)
    sodium.crypto_secretstream_xchacha20poly1305_init_pull(state, header, derive(purpose, master))
    overhead = sodium.crypto_secretstream_xchacha20poly1305_ABYTES
    while True:
        size, = struct.unpack(">I", read_exact(4))
        if not overhead <= size <= BLOCK + overhead:
            raise ValueError("フレーム長が不正です")
        try:
            data, tag = sodium.crypto_secretstream_xchacha20poly1305_pull(state, read_exact(size))
        except CryptoError as exc:
            raise ValueError("暗号化ファイルの認証に失敗しました") from exc
        if tag == sodium.crypto_secretstream_xchacha20poly1305_TAG_FINAL:
            if data or stream.read(1):
                raise ValueError("暗号化ファイルの終端が不正です")
            return
        if tag != sodium.crypto_secretstream_xchacha20poly1305_TAG_MESSAGE or not data:
            raise ValueError("フレームが不正です")
        yield data
