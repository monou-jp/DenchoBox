"""初期設定ウィザード・ログイン・2要素認証・アカウント設定。"""
import datetime as dt
import functools
import hmac
import re
import time

from bottle import abort, request

from . import config, database as s, security
from .models import Partner, Session, User
from .web import (app, check_csrf, current_session, current_user, end_session, flash, go,
                  log, login_required, public_csrf, render, start_session, write_request)

LOCK_AFTER = 5
LOCK_MINUTES = 15


def auth_transaction(fn):
    @functools.wraps(fn)
    def wrapper():
        if request.method == "POST":
            with write_request():
                return fn()
        return fn()
    return wrapper


def safe_next():
    path = request.query.get("next") or request.forms.get("next") or "/"
    return path if re.fullmatch(r"/(?!/)[a-zA-Z0-9_./?=&%-]*", path) else "/"


def failed(user):
    user.failed_count += 1
    if user.failed_count >= LOCK_AFTER:
        user.locked_until = dt.datetime.now() + dt.timedelta(minutes=LOCK_MINUTES)
        user.failed_count = 0
        Session.delete().where(Session.user == user, Session.pending_2fa == True).execute()
    user.save(only=[User.locked_until, User.failed_count])


def consume_code(user, secret):
    code = request.forms.get("code", "").strip().replace(" ", "")
    if not security.verify_totp(secret, code):
        return False
    key = f"totp_counter_{user.id}"
    now = int(time.time() // 30)
    for counter in range(now - 1, now + 2):
        if counter > int(s.get(key, "-1")) and hmac.compare_digest(security._hotp(secret, counter), code):
            s.put(key, counter)
            return True
    return False


# ---- 初期設定ウィザード ------------------------------------------------------
@app.route("/setup", method=["GET", "POST"])
@auth_transaction
def setup():
    if s.get_bool("setup_done"):
        if not User.select().exists():
            abort(403, "管理者に連絡してください")
        go("/")
    has_admin = User.select().where(User.role == "admin").exists()
    if has_admin:
        if not current_user():
            go("/login", next="/setup?step=2")
        if not current_user().is_admin:
            abort(403)
        step = {"2": 2, "3": 3, "4": 4}.get(request.query.get("step"), 2)
        token = current_session().csrf
    else:
        if config.COOKIE_SECURE or request.environ.get("REMOTE_ADDR") not in ("127.0.0.1", "::1") or request.urlparts.hostname not in ("localhost", "127.0.0.1", "::1"):
            abort(403, "サーバで python manage.py init を実行してください。")
        step = 1
        token = public_csrf()
    error = None
    if request.method == "POST":
        if step > 1:
            check_csrf()
        f = request.forms
        try:
            if step == 1:
                if has_admin:
                    go("/setup", step=2)
                login = f.getunicode("login", "").strip()
                pw = f.getunicode("password", "")
                if not login or not f.getunicode("business_name", "").strip():
                    raise ValueError("事業者名とログインIDは必須です")
                p = security.password_problem(pw)
                if p:
                    raise ValueError(p)
                if pw != f.getunicode("password2", ""):
                    raise ValueError("確認用パスワードが一致しません")
                s.put("business_name", f.getunicode("business_name").strip())
                s.put("representative", f.getunicode("representative", "").strip())
                user = User.create(login=login, name=f.getunicode("name", "").strip() or login,
                                   email=f.getunicode("email", "").strip(), role="admin",
                                   password_hash=security.hash_password(pw))
                start_session(user)
                request.environ["dbx.user"] = user
                log("setup.admin_created", user.login)
                go("/setup", step=2)
            elif step == 2:
                if (f.get("entity_type") not in ("individual", "corporation")
                        or f.get("fiscal_year_end_month") not in {str(i) for i in range(1, 13)}
                        or f.get("retention_years") not in ("7", "10")):
                    raise ValueError("保存条件が不正です")
                s.put("entity_type", f.getunicode("entity_type", "individual"))
                s.put("fiscal_year_end_month", f.getunicode("fiscal_year_end_month", "12"))
                s.put("retention_years", f.getunicode("retention_years", "7"))
                s.put("sales_under_50m", "1" if f.get("sales_under_50m") else "0")
                log("setup.policy", detail=f"entity={s.get('entity_type')} years={s.get('retention_years')}")
                go("/setup", step=3)
            elif step == 3:
                s.put("doc_types", f.getunicode("doc_types", ""))
                for line in f.getunicode("partners", "").splitlines():
                    if line.strip():
                        Partner.get_or_create(name=line.strip())
                go("/setup", step=4)
            elif step == 4:
                created = []
                accounts = []
                for role in ("user", "viewer"):
                    login = f.getunicode(f"{role}_login", "").strip()
                    if not login:
                        continue
                    pw = f.getunicode(f"{role}_password", "")
                    p = security.password_problem(pw)
                    if p:
                        raise ValueError(f"{User.ROLES[role]}: {p}")
                    if login in created or User.select().where(User.login == login).exists():
                        raise ValueError(f"ログインID {login} は使われています")
                    accounts.append(dict(login=login, name=f.getunicode(f"{role}_name", "").strip() or login,
                                         role=role, password_hash=security.hash_password(pw)))
                    created.append(login)
                for account in accounts:
                    User.create(**account)
                s.put("setup_done", "1")
                log("setup.done", detail=",".join(created))
                flash("初期設定が終わりました。まずは「入れる」から電子取引データを登録してみましょう。")
                go("/")
        except ValueError as e:
            error = str(e)
    return render("setup.html", step=step, csrf=token, error=error, form=request.forms, hide_nav=True)


# ---- ログイン -----------------------------------------------------------------
@app.route("/login", method=["GET", "POST"])
@auth_transaction
def login():
    if not User.select().exists():
        go("/setup")
    error = None
    token = public_csrf()
    nxt = safe_next()
    if request.method == "POST":
        demo_login = request.forms.getunicode("demo_login", "").strip()
        if config.DEMO_MODE and demo_login and s.get_bool("demo_seeded"):
            from .demo import DEMO_ACCOUNTS
            acct = next((a for a in DEMO_ACCOUNTS if a["login"] == demo_login), None)
            if not acct:
                abort(403)
            user = User.get_or_none(User.login == demo_login, User.role == acct["role"])
            if user and user.active and not user.totp_enabled:
                user.last_login_at = dt.datetime.now()
                user.save(only=[User.last_login_at])
                start_session(user)
                request.environ["dbx.user"] = user
                log("login", user.login, "demo_quick")
                go(nxt)
        login_id = request.forms.getunicode("login", "").strip()
        pw = request.forms.getunicode("password", "")
        user = User.get_or_none(User.login == login_id)
        now = dt.datetime.now()
        if user and user.locked_until and user.locked_until > now:
            error = "ログインに続けて失敗したため、しばらくロックしています。時間をおいて試してください。"
            log("login.locked", login_id)
        elif user and user.active and security.check_password(pw, user.password_hash):
            if user.totp_enabled:
                start_session(user, pending_2fa=True)
                log("login.password_ok", login_id)
                go("/login/2fa", next=nxt)
            user.failed_count = 0
            user.locked_until = None
            user.last_login_at = now
            user.save()
            start_session(user)
            request.environ["dbx.user"] = user
            log("login", login_id)
            go(nxt)
        else:
            if user:
                failed(user)
            log("login.failed", user.login if user else "(unknown)")
            error = "ログインIDまたはパスワードが違います。"
    return render("login.html", error=error, next=nxt, csrf=token)


@app.route("/login/2fa", method=["GET", "POST"])
@auth_transaction
def login_2fa():
    user = request.environ.get("dbx.pending_user")
    sess = current_session()
    if not user or not sess:
        go("/login")
    error = None
    nxt = safe_next()
    if request.method == "POST":
        check_csrf()
        if not Session.get_or_none(Session.token_hash == sess.token_hash, Session.pending_2fa == True):
            abort(403)
        user = User.get_by_id(user.id)
        if not user.active or not user.totp_enabled or (user.locked_until and user.locked_until > dt.datetime.now()):
            abort(403)
        if consume_code(user, user.totp_secret):
            user.failed_count, user.locked_until = 0, None
            user.last_login_at = dt.datetime.now()
            user.save()
            start_session(user)
            request.environ["dbx.user"] = user
            log("login", user.login, "2fa")
            go(nxt)
        failed(user)
        log("login.2fa_failed", user.login)
        error = "確認コードが違います。"
    return render("login_2fa.html", error=error, next=nxt, csrf_override=sess.csrf)


@app.post("/logout")
def logout():
    check_csrf()
    if current_user():
        log("logout", current_user().login)
    end_session()
    go("/login")


# ---- アカウント ---------------------------------------------------------------
@app.route("/account", method=["GET", "POST"])
@login_required()
def account():
    user = current_user()
    error = None
    new_secret = None
    if request.method == "POST":
        action = request.forms.get("action")
        if config.DEMO_MODE and action in ("password", "2fa_start", "2fa_enable", "2fa_disable"):
            abort(403, "デモでは変更できません")
        if action in ("2fa_start", "2fa_enable") and user.totp_enabled:
            abort(403)
        if action == "password":
            if not request.environ.get("dbx.reauthenticated") and not security.check_password(request.forms.getunicode("current", ""), user.password_hash):
                error = "現在のパスワードが違います"
            else:
                p = security.password_problem(request.forms.getunicode("password", ""))
                if p:
                    error = p
                elif request.forms.getunicode("password") != request.forms.getunicode("password2"):
                    error = "確認用パスワードが一致しません"
                else:
                    user.password_hash = security.hash_password(request.forms.getunicode("password"))
                    user.save(only=[User.password_hash])
                    Session.delete().where(Session.user == user).execute()
                    start_session(user)
                    log("account.password_changed", user.login)
                    flash("パスワードを変更しました")
                    go("/account")
        elif action == "2fa_start":
            new_secret = security.new_totp_secret()
        elif action == "2fa_enable":
            secret = request.forms.get("secret", "")
            if not hmac.compare_digest(request.forms.get("proof", "").encode(),
                                       security.token_hash(current_session().csrf + secret).encode()):
                abort(403)
            if consume_code(user, secret):
                user.totp_secret, user.totp_enabled = secret, True
                user.save(only=[User.totp_secret, User.totp_enabled])
                Session.delete().where(Session.user == user).execute()
                start_session(user)
                log("account.2fa_enabled", user.login)
                flash("2要素認証を有効にしました。次回のログインから確認コードが必要です。")
                go("/account")
            error = "確認コードが違います。アプリに表示されている6桁を入力してください。"
            new_secret = secret
        elif action == "2fa_disable":
            if user.is_admin and (config.PRODUCTION or s.get_bool("require_2fa_admin")):
                abort(403, "管理者の2要素認証は必須です")
            if not request.environ.get("dbx.reauthenticated") and not security.check_password(request.forms.getunicode("current", ""), user.password_hash):
                error = "現在のパスワードが違います"
            else:
                user.totp_secret, user.totp_enabled = "", False
                user.save(only=[User.totp_secret, User.totp_enabled])
                Session.delete().where(Session.user == user).execute()
                start_session(user)
                log("account.2fa_disabled", user.login)
                flash("2要素認証を無効にしました", "warning")
                go("/account")
    uri = security.totp_uri(new_secret, user.login, s.get("business_name") or "DenchoBox") if new_secret else None
    return render("account.html", error=error, new_secret=new_secret, totp_uri=uri,
                  proof=security.token_hash(current_session().csrf + new_secret) if new_secret else None)
