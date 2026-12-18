#!/usr/bin/env python3
"""DenchoBox 管理コマンド

  python manage.py run [--host 127.0.0.1] [--port 8080]   開発・小規模用サーバで起動
  python manage.py init                                   DB作成と管理者の作成（対話式）
  python manage.py create-user LOGIN ROLE                 ユーザー追加（admin/user/viewer）
  python manage.py verify                                 整合性チェック（cron で定期実行推奨）
  python manage.py backup [DIR]                           バックアップ（暗号化時 .dbx）を作成
  python manage.py restore FILE [--force]                  バックアップから復元
  python manage.py import-zip ZIP --login LOGIN           index.csv＋原本の ZIP を一括登録（移行用）
  python manage.py import-dir DIR --login LOGIN           フォルダ内のファイルを未確定データとして取り込み
  python manage.py demo-seed                              デモデータ投入（空のDBに対して）
  python manage.py demo-reset                             デモデータを全消去して入れ直す（公開デモ用）
  python manage.py reset-password LOGIN                   パスワードと2要素認証の再設定
"""
import argparse
import getpass
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
lib = Path(__file__).resolve().parent / "lib"
if lib.exists():
    sys.path.insert(0, str(lib))

from denchobox import audit, config, database, security, services  # noqa: E402
from denchobox.app import create_app  # noqa: E402
from denchobox.models import Session, User, db  # noqa: E402


def ensure_db(initialize=False):
    create_app(initialize=initialize)
    db.connect(reuse_if_open=True)


def ask_password():
    while True:
        pw = getpass.getpass("パスワード: ")
        p = security.password_problem(pw)
        if p:
            print(p)
            continue
        if pw != getpass.getpass("もう一度: "):
            print("一致しません")
            continue
        return pw


def cmd_run(a):
    if config.PRODUCTION:
        sys.exit("本番では開発サーバーを使用できません。HTTPS 終端の背後で wsgi:application を起動してください")
    app = create_app()
    from bottle import run
    print(f"http://{a.host}:{a.port}{config.BASE_PATH}/ で起動します（Ctrl+C で終了）")
    run(app, host=a.host, port=a.port, server="wsgiref" if not a.server else a.server, quiet=False)


def cmd_init(a):
    ensure_db(initialize=True)
    if User.select().where(User.role == "admin").exists():
        print("管理者は作成済みです")
        return
    business_name = input("事業者名: ").strip()
    login = input("管理者ログインID: ").strip()
    name = input("表示名: ").strip() or login
    if not login or not business_name:
        sys.exit("事業者名・ログインIDは必須です")
    password_hash = security.hash_password(ask_password())
    with audit._tx():
        if User.select().where(User.role == "admin").exists():
            sys.exit("管理者は作成済みです")
        database.put("business_name", business_name)
        User.create(login=login, name=name, role="admin", password_hash=password_hash)
        audit.oplog("cli.init", login)
    print("作成しました。ブラウザでログインし、初期設定の続き（保存期間など）を確認してください。")


def cmd_create_user(a):
    ensure_db()
    if a.role not in User.ROLES:
        sys.exit("ROLE は admin / user / viewer のいずれか")
    if not a.login.strip():
        sys.exit("ログインIDは必須です")
    password_hash = security.hash_password(ask_password())
    with audit._tx():
        User.create(login=a.login, name=a.name or a.login, role=a.role, password_hash=password_hash)
        audit.oplog("cli.create_user", a.login, a.role)
    print("作成しました")


def cmd_reset_password(a):
    ensure_db()
    u = User.get(User.login == a.login)
    u.password_hash = security.hash_password(ask_password())
    u.totp_enabled, u.totp_secret, u.failed_count, u.locked_until = False, "", 0, None
    with audit._tx():
        u.save(only=[User.password_hash, User.totp_enabled, User.totp_secret, User.failed_count, User.locked_until])
        Session.delete().where(Session.user == u).execute()
        audit.oplog("cli.reset_password", u.login)
    print("再設定しました（2要素認証は解除されています）")


def open_existing():
    if not config.DB_URL and not (config.DATA_DIR / "denchobox.sqlite3").is_file():
        sys.exit("対象のデータベースがありません。DENCHOBOX_DATA を確認してください")
    database.connect()
    db.connect()


def cmd_verify(a):
    open_existing()
    saved = json.loads(Path(a.checkpoint).read_text(encoding="utf-8")) if a.checkpoint else None
    if a.checkpoint and saved is None:
        sys.exit("控えの形式が不正です")
    r = services.verify_integrity(check_files=not a.skip_files, checkpoint=saved)
    for it in r["items"]:
        print(("OK " if it["ok"] else "NG ") + it["name"] + " — " + it["detail"])
        for p in it["problems"]:
            print("    - " + p)
    print("履歴チェーン末尾:", r["history_tail"])
    if r["ok"]:
        entry = audit.oplog("cli.verify", detail="OK")
        r.update(oplog_count=entry.seq, oplog_tail=entry.hash)
    print("操作ログ末尾:", r["oplog_tail"])
    if r["ok"] and a.save_checkpoint:
        with open(a.save_checkpoint, "x", encoding="utf-8") as f:
            json.dump(audit.checkpoint(r), f, indent=2)
    sys.exit(0 if r["ok"] else 1)


def cmd_backup(a):
    if a.keep < 0:
        sys.exit("--keep は0以上で指定してください")
    open_existing()
    from denchobox import backup, vault
    dest = Path(a.dir).resolve() if a.dir else config.DATA_DIR / "backups"
    if not a.dir:
        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    p = backup.create_backup(dest)
    if vault.enabled():
        with backup.checked_backup(p):
            pass
    audit.oplog("cli.backup", os.path.basename(p))
    print(p)
    if a.keep:
        files = sorted(dest.glob("denchobox_backup_*" + Path(p).suffix),
                       key=lambda item: (item == Path(p), item.stat().st_mtime_ns))
        for old in files[:-a.keep]:
            old.unlink()


def cmd_check_backup(a):
    from denchobox import backup, vault
    vault.configure(config.DB_URL)
    with backup.checked_backup(a.file):
        print("バックアップのDB・履歴・操作ログ・原本を検証しました")


def cmd_restore(a):
    database.connect()
    from denchobox import backup
    saved = backup.restore_backup(a.zip, force=a.force)
    audit.oplog("cli.restore", Path(a.zip).name)
    print(f"復元しました。以前のデータは {saved} に退避しています。続けて verify を実行してください。")


def cmd_import_zip(a):
    ensure_db()
    u = User.get(User.login == a.login)
    if not u.active or not u.is_admin:
        sys.exit("有効な管理者を指定してください")
    r = services.import_zip(a.zip, u)
    audit.oplog("cli.import_zip", detail=str(r["ok"]), user=u)
    print(f"登録 {r['ok']} 件")
    for e in r["errors"]:
        print("  " + e)


def cmd_import_dir(a):
    ensure_db()
    u = User.get(User.login == a.login)
    if not u.active or not u.can_edit:
        sys.exit("有効な登録権限が必要です")
    if not a.electronic:
        sys.exit("--electronic（電子で授受したデータであることの確認）を付けてください。紙のスキャンは対象外です。")
    n = 0
    for p in sorted(Path(a.dir).iterdir()):
        if p.is_file() and not p.name.startswith("."):
            with open(p, "rb") as f:
                try:
                    rec = services.upload(f, p.name, u, electronic_confirmed=True)
                    print(f"{rec.record_no}  {p.name}")
                    n += 1
                    if a.move_to:
                        Path(a.move_to).mkdir(parents=True, exist_ok=True)
                        shutil.move(str(p), Path(a.move_to) / p.name)
                except services.ServiceError as e:
                    print(f"スキップ {p.name}: {e}")
    audit.oplog("cli.import_dir", detail=str(n), user=u)
    print(f"{n} 件を未確定データとして取り込みました。画面の「未確定」から取引情報を確定してください。")


def check_demo():
    if (not config.DEMO_MODE or not os.environ.get("DENCHOBOX_DATA") or config.DB_URL
            or config.FILES_DIR != config.DATA_DIR / "files" or config.DATA_DIR == config.BASE_DIR / "data"):
        sys.exit("デモ専用の DENCHOBOX_DATA と DENCHOBOX_DEMO=1、標準の SQLite・保存先が必要です")


def cmd_demo_seed(a):
    check_demo()
    ensure_db()
    from denchobox import demo
    with audit._tx():
        demo.seed()
        audit.oplog("cli.demo_seed")
    print("デモデータを投入しました。ログイン: demo / demo-pass-2026（管理者）, keiri / keiri-pass-2026, zeirishi / zeirishi-pass-2026")


def cmd_demo_reset(a):
    check_demo()
    if not a.yes:
        sys.exit("デモデータの消去には --yes が必要です")
    if (config.DATA_DIR / "denchobox.sqlite3").exists():
        open_existing()
        if not database.get_bool("demo_seeded"):
            sys.exit("デモ投入済みのDB以外は初期化できません")
        from denchobox import storage
        from denchobox.models import FileVersion
        names = {f.stored_name for f in FileVersion.select()}
        db.close()
        for name in names:
            storage.remove(name)
        for name in ("denchobox.sqlite3", "denchobox.sqlite3-wal", "denchobox.sqlite3-shm"):
            (config.DATA_DIR / name).unlink(missing_ok=True)
    cmd_demo_seed(a)


def cmd_keygen(a):
    from denchobox import vault
    vault.generate(a.path)
    print("保存用鍵を新規作成しました。別媒体にも安全に保管してください。")


def cmd_archive(a):
    from denchobox import archive, vault
    if a.cmd in ("audit-init", "audit-export"):
        vault.configure(config.DB_URL)
        if a.cmd == "audit-init":
            archive.initialize()
            print("外部保管先を初期化しました")
        else:
            archive.export_batch(a.filename, a.output)
            print("監査データを平文で出力しました。取り扱いに注意してください")
    else:
        open_existing()
        if a.cmd == "audit-status":
            ok, message = archive.status(a.max_age)
            print(message)
            sys.exit(0 if ok else 1)
        counts = archive.sync(verify_only=a.cmd == "audit-verify")
        print(f"照合済み 履歴 {counts['history']} 件、操作ログ {counts['oplog']} 件")


def cmd_encrypt_copy(a):
    from denchobox import migration
    migration.encrypt_copy(Path(a.destination), a.new_key)
    print("暗号化コピーと検証が完了しました。既存環境を停止したまま新しい保存先と鍵に切り替えてください")


def main():
    ap = argparse.ArgumentParser(description="DenchoBox 管理コマンド")
    sp = ap.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("run"); r.add_argument("--host", default="127.0.0.1"); r.add_argument("--port", type=int, default=8080); r.add_argument("--server"); r.set_defaults(fn=cmd_run)
    sp.add_parser("init").set_defaults(fn=cmd_init)
    c = sp.add_parser("create-user"); c.add_argument("login"); c.add_argument("role"); c.add_argument("--name"); c.set_defaults(fn=cmd_create_user)
    c = sp.add_parser("reset-password"); c.add_argument("login"); c.set_defaults(fn=cmd_reset_password)
    v = sp.add_parser("verify"); v.add_argument("--skip-files", action="store_true"); v.add_argument("--checkpoint"); v.add_argument("--save-checkpoint"); v.set_defaults(fn=cmd_verify)
    b = sp.add_parser("backup"); b.add_argument("dir", nargs="?"); b.add_argument("--keep", type=int, default=0); b.set_defaults(fn=cmd_backup)
    rs = sp.add_parser("restore"); rs.add_argument("zip"); rs.add_argument("--force", action="store_true"); rs.set_defaults(fn=cmd_restore)
    iz = sp.add_parser("import-zip"); iz.add_argument("zip"); iz.add_argument("--login", required=True); iz.set_defaults(fn=cmd_import_zip)
    idr = sp.add_parser("import-dir"); idr.add_argument("dir"); idr.add_argument("--login", required=True)
    idr.add_argument("--electronic", action="store_true"); idr.add_argument("--move-to"); idr.set_defaults(fn=cmd_import_dir)
    sp.add_parser("demo-seed").set_defaults(fn=cmd_demo_seed)
    d = sp.add_parser("demo-reset"); d.add_argument("--yes", action="store_true"); d.set_defaults(fn=cmd_demo_reset)
    key = sp.add_parser("keygen", help="保存用鍵を新規作成")
    key.add_argument("path")
    key.set_defaults(fn=cmd_keygen)
    copy = sp.add_parser("encrypt-copy", help="停止中の既存データを別の保存先へ暗号化コピー")
    copy.add_argument("destination")
    copy.add_argument("--new-key", required=True)
    copy.set_defaults(fn=cmd_encrypt_copy)
    check = sp.add_parser("verify-backup", help="保存先を置換せずにバックアップを検査")
    check.add_argument("file")
    check.set_defaults(fn=cmd_check_backup)
    for name in ("audit-init", "audit-sync", "audit-verify", "audit-status", "audit-export"):
        cmd = sp.add_parser(name)
        if name == "audit-status":
            cmd.add_argument("--max-age", type=int, default=15, help="同期の許容経過時間（分）")
        if name == "audit-export":
            cmd.add_argument("filename")
            cmd.add_argument("output")
        cmd.set_defaults(fn=cmd_archive)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
