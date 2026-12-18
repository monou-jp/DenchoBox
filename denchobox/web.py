"""Web 共通部品：Bottle アプリ、テンプレート、認証、CSRF。"""
import datetime as dt
import functools
import json
import hmac
import re
import secrets
from contextlib import contextmanager
from typing import Optional
from urllib.parse import urlencode

import bottle
from bottle import abort, request, response
from jinja2 import ChoiceLoader, Environment, FileSystemLoader, select_autoescape

from . import __version__, audit, config, vault, database as s, demo, hooks, security
from .models import Record, Session, User, db

app = bottle.Bottle()
bottle.BaseRequest.MEMFILE_MAX = 1024 * 1024 * 2
COOKIE = "dbx_sid"
PKG_DIR = config.BASE_DIR / "denchobox"

jenv = Environment(
    loader=ChoiceLoader([FileSystemLoader(str(config.CUSTOM_TEMPLATES_DIR)),
                         FileSystemLoader(str(PKG_DIR / "templates"))]),
    autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)


def url(path="/", **params):
    q = {k: v for k, v in params.items() if v not in (None, "")}
    return config.BASE_PATH + path + ("?" + urlencode(q) if q else "")


def yen(v):
    if v is None or v == "":
        return ""
    return f"{int(v):,}"


def fmt_dt(v, f="%Y-%m-%d %H:%M"):
    if not v:
        return ""
    if isinstance(v, str):
        return v
    return v.strftime(f)


def human_size(n):
    n = n or 0
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}"
        n /= 1024
    return f"{n:.1f}TB"


def hval(v, key):
    """履歴表示用に値を読みやすくする（保存値そのものは変えない）。"""
    if v is None or v == "":
        return ""
    if key == "status":
        return Record.STATUS.get(v, v)
    if key == "direction":
        return Record.DIRECTION.get(v, v)
    if key == "amount":
        return yen(v)
    return v


jenv.filters.update(hval=hval, yen=yen, dt=fmt_dt, size=human_size,
                    )
jenv.globals.update(url=url, version=__version__, source_url=config.SOURCE_URL,
                    demo_accounts=demo.DEMO_ACCOUNTS, Record=Record, User=User)


def current_user() -> Optional[User]:
    return request.environ.get("dbx.user")


def current_session() -> Optional[Session]:
    return request.environ.get("dbx.session")


def client_ip():
    return request.environ.get("REMOTE_ADDR", "")


def log(action, target="", detail=""):
    audit.oplog(action, target, detail, user=current_user(), ip=client_ip())


def nav_items(user):
    items = []
    hooks.call("nav_items", items, user)
    return items


def render(name, **ctx):
    from .models import Record as R
    user = current_user()
    sess = current_session()
    drafts = 0
    if user and user.can_edit:
        drafts = R.select().where(R.status == "draft").count()
    base = {"user": user, "csrf": sess.csrf if sess else "", "settings": s, "path": request.path,
            "flashes": pop_flashes(), "draft_count": drafts, "extra_nav": nav_items(user) if user else [],
            "now": dt.datetime.now(), "today": dt.date.today()}
    base["demo"] = config.DEMO_MODE
    base["production"] = config.PRODUCTION
    base.update(ctx)
    return jenv.get_template(name).render(**base)


# ---- flash ----------------------------------------------------------------
def flash(msg, kind="success"):
    f = request.environ.setdefault("dbx.flash_out", [])
    if len(f) >= 3:
        return
    f.append([kind, str(msg)[:110]])
    response.set_cookie("dbx_flash", json.dumps(f), path=config.BASE_PATH or "/",
                        httponly=True, samesite="lax", secure=config.COOKIE_SECURE)


def pop_flashes():
    raw = request.get_cookie("dbx_flash")
    if not raw or request.environ.get("dbx.flash_read"):
        return []
    request.environ["dbx.flash_read"] = True
    response.delete_cookie("dbx_flash", path=config.BASE_PATH or "/", secure=config.COOKIE_SECURE)
    try:
        items = json.loads(raw)
        return [item for item in items if isinstance(item, list) and len(item) == 2] if isinstance(items, list) else []
    except ValueError:
        return []


def go(path, **params):
    # 相対 Location にして Host やプロキシのスキームに依存しない。
    response.status = 303
    response.set_header("Location", url(path, **params))
    raise response.copy(cls=bottle.HTTPResponse)


def public_csrf():
    token = request.get_cookie("dbx_form")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token or ""):
        token = secrets.token_urlsafe(32)
        response.set_cookie("dbx_form", token, path=config.BASE_PATH or "/", secure=config.COOKIE_SECURE,
                            httponly=True, samesite="strict")
    if request.method == "POST" and not hmac.compare_digest(
            token.encode(), request.forms.get("_csrf", "").encode()):
        abort(403, "フォームを再読み込みしてください")
    return token


@contextmanager
def write_request():
    """正常なリダイレクトではコミットし、例外では操作とログを一緒に戻す。"""
    with audit._tx():
        try:
            yield
        except bottle.HTTPResponse as result:
            if not 300 <= result.status_code < 400:
                raise
            redirect_result = result
        else:
            return
    raise redirect_result



# ---- リクエスト前後 --------------------------------------------------------
@app.hook("before_request")
def _before():
    if request.method == "POST":
        if request.content_length < 0:
            abort(411)
        if request.content_length > (config.MAX_UPLOAD_MB * 5 + 1) * 1024 ** 2:
            abort(413, "送信サイズの上限を超えました")
    db.connect(reuse_if_open=True)
    request.environ["dbx.user"] = None
    tok = request.get_cookie(COOKIE)
    if not tok:
        return
    sess = Session.get_or_none(Session.token_hash == security.token_hash(tok))
    if not sess:
        return
    now = dt.datetime.now()
    expired = sess.expires_at <= now or (config.PRODUCTION and now - sess.created_at >= dt.timedelta(hours=12))
    if expired or not sess.user.active or sess.user.role not in User.ROLES:
        sess.delete_instance()
        return
    request.environ["dbx.session"] = sess
    if sess.pending_2fa:
        request.environ["dbx.pending_user"] = sess.user
        return
    # スライディング期限
    minutes = int(s.get("session_minutes") or 120)
    if (sess.expires_at - dt.datetime.now()).total_seconds() < minutes * 60 - 300:
        sess.expires_at = security.session_expiry(minutes)
        sess.save(only=[Session.expires_at])
    request.environ["dbx.user"] = sess.user


@app.hook("after_request")
def _after():
    if request.environ.get("dbx.conflict"):
        log("record.conflict", request.environ["dbx.conflict"])
    response.set_header("Cache-Control", "private, no-store")
    response.set_header("X-Content-Type-Options", "nosniff")
    response.set_header("Referrer-Policy", "no-referrer")
    if not response.get_header("Content-Security-Policy"):
        response.set_header("Content-Security-Policy", "base-uri 'none'; object-src 'none'; frame-ancestors 'self'; form-action 'self'")
    response.set_header("X-Frame-Options", "SAMEORIGIN")
    if not db.is_closed():
        db.close()


def start_session(user: User, pending_2fa=False) -> Session:
    if current_session():
        current_session().delete_instance()
    Session.delete().where(Session.expires_at < dt.datetime.now()).execute()
    tok = security.new_token()
    minutes = int(s.get("session_minutes") or 120)
    sess = Session.create(token_hash=security.token_hash(tok), user=user, csrf=security.new_token(),
                          expires_at=security.session_expiry(10 if pending_2fa else minutes),
                          pending_2fa=pending_2fa, ip=client_ip())
    response.set_cookie(COOKIE, tok, path=config.BASE_PATH or "/", httponly=True, samesite="lax",
                        secure=config.COOKIE_SECURE)
    request.environ["dbx.session"] = sess
    return sess


def end_session():
    sess = current_session()
    if sess:
        sess.delete_instance()
    request.environ.pop("dbx.session", None)
    response.delete_cookie(COOKIE, path=config.BASE_PATH or "/", secure=config.COOKIE_SECURE)


# ---- デコレータ ------------------------------------------------------------
def check_csrf():
    sess = current_session()
    tok = request.forms.get("_csrf") or request.headers.get("X-CSRF-Token")
    if not sess or not tok or not hmac.compare_digest(tok.encode(), sess.csrf.encode()):
        log("csrf.denied", request.path)
        abort(403, "画面の有効期限が切れました。再読み込みしてからもう一度操作してください。")


def reauthenticate():
    """本番の機密操作ではパスワードを再検証。失敗ログを更新処理と別に確定する。"""
    field = None
    if request.path in ("/admin/users", "/admin/settings"):
        field = "_reauth"
    elif request.path == "/admin/backup" or (request.path == "/admin/retention"
                                              and request.forms.get("action") == "approve"):
        field = "password"
    elif request.path == "/account" and request.forms.get("action") in ("password", "2fa_start", "2fa_disable"):
        field = "current"
    if not field:
        return

    with audit._tx():
        user = User.get_by_id(current_user().id)
        if (not user.active or not Session.get_or_none(Session.token_hash == current_session().token_hash)
                or (user.locked_until and user.locked_until > dt.datetime.now())):
            abort(403)
        if security.check_password(request.forms.getunicode(field, ""), user.password_hash):
            request.environ["dbx.reauthenticated"] = True
            return
        user.failed_count += 1
        if user.failed_count >= 5:
            user.failed_count = 0
            user.locked_until = dt.datetime.now() + dt.timedelta(minutes=15)
            Session.delete().where(Session.user == user).execute()
            log("reauth.locked", request.path)
        user.save(only=[User.failed_count, User.locked_until])
        log("reauth.failed", request.path)
    abort(403, "現在のパスワードを確認してください")


def login_required(*roles):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            if not s.get_bool("setup_done") and not User.select().exists():
                go("/setup")
            user = current_user()
            if not user:
                go("/login", next=request.fullpath)
            if not s.get_bool("setup_done") and user.is_admin and request.path != "/account":
                go("/setup", step=2)
            if roles and user.role not in roles:
                log("access.denied", request.path)
                abort(403, "この画面を表示する権限がありません。")
            if request.method == "POST":
                check_csrf()
            if user.is_admin and (config.PRODUCTION or s.get_bool("require_2fa_admin")) and not user.totp_enabled \
                    and request.path not in ("/account", "/logout"):
                flash("管理者は2要素認証の設定が必要です。", "warning")
                go("/account")
            if config.PRODUCTION and request.method == "POST":
                reauthenticate()
            if request.method == "POST" and request.path not in ("/admin/retention", "/admin/backup", "/admin/integrity"):
                with write_request():
                    if not Session.get_or_none(Session.id == current_session().id, Session.token_hash == current_session().token_hash):
                        abort(403)
                    return fn(*a, **kw)
            return fn(*a, **kw)
        return wrapper
    return deco


@app.error(409)
@app.error(403)
@app.error(404)
@app.error(500)
def _err(e):
    try:
        return render("error.html", error=e)
    except Exception:
        return f"<h1>{e.status_code}</h1><p>{bottle.html_escape(str(e.body))}</p>"


def download_zip(path, filename):
    from pathlib import Path
    response.content_type = "application/octet-stream" if filename.endswith(".dbx") else "application/zip"
    response.set_header("Content-Disposition", f"attachment; filename={filename}")
    decrypt_export = Path(path).suffix == ".dbx" and filename.endswith(".zip")
    if not decrypt_export:
        response.set_header("Content-Length", str(Path(path).stat().st_size))
    try:
        with open(path, "rb") as stream:
            if decrypt_export:
                yield from vault.unseal(stream, b"export")
            else:
                yield from iter(lambda: stream.read(262144), b"")
    finally:
        Path(path).unlink(missing_ok=True)
