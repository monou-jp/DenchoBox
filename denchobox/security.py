"""パスワード・2要素認証（TOTP, RFC 6238）・セッション。外部ライブラリに依存しない。"""
import base64
import datetime as dt
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse
from typing import Optional

from . import config

PBKDF2_ITER = 600_000


# ---- パスワード ---------------------------------------------------------
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, PBKDF2_ITER)
    return f"pbkdf2_sha256${PBKDF2_ITER}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        algo, it, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt), int(it))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except Exception:
        return False


def password_problem(pw: str) -> Optional[str]:
    if len(pw) < 10:
        return "パスワードは10文字以上にしてください"
    if pw.isdigit() or pw.isalpha():
        return "英字と数字（または記号）を混ぜてください"
    return None


# ---- TOTP ---------------------------------------------------------------
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def totp_now(secret: str, t: Optional[float] = None) -> str:
    return _hotp(secret, int((t or time.time()) // 30))


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    code = (code or "").strip().replace(" ", "")
    if not secret or len(code) != 6 or not code.isascii() or not code.isdigit():
        return False
    c = int(time.time() // 30)
    try:
        return any(hmac.compare_digest(_hotp(secret, c + i), code) for i in range(-window, window + 1))
    except (ValueError, TypeError):
        return False


def totp_uri(secret: str, account: str, issuer: str = "DenchoBox") -> str:
    label = urllib.parse.quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={urllib.parse.quote(issuer)}&digits=6&period=30"


# ---- トークン -----------------------------------------------------------
def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hmac.new(config.secret_key(), token.encode(), hashlib.sha256).hexdigest()


def session_expiry(minutes: int) -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0) + dt.timedelta(minutes=minutes)
