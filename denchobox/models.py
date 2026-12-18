"""データモデル（Peewee）。

テーブルの役割
- Record       : 取引情報（日付・金額・取引先…）。1件の電子取引データ = 1 Record
- FileVersion  : 原本ファイル。上書きせず版を積み上げる（差し替え = 新しい版）
- History      : 訂正削除履歴。追記のみ・ハッシュチェーンで改ざん検知
- OpLog        : 操作ログ（ログイン・閲覧・ダウンロード・設定変更…）。同じく追記のみ
- MonthlyCheck : 税理士等の「月次確認済み」マーク
"""
import datetime as dt
import json

from peewee import (BooleanField, CharField, DatabaseProxy, DateField,
                    DateTimeField, ForeignKeyField, IntegerField, Model,
                    TextField, BigIntegerField)

db = DatabaseProxy()


def now():
    return dt.datetime.now().replace(microsecond=0)


class Base(Model):
    class Meta:
        database = db


class Setting(Base):
    key = CharField(primary_key=True)
    value = TextField(default="")


class User(Base):
    ROLES = {"admin": "管理者", "user": "一般ユーザー", "viewer": "閲覧者（税理士等）"}
    login = CharField(unique=True)
    name = CharField()
    email = CharField(default="")
    role = CharField(default="user")
    password_hash = CharField()
    totp_secret = CharField(default="")
    totp_enabled = BooleanField(default=False)
    active = BooleanField(default=True)
    failed_count = IntegerField(default=0)
    locked_until = DateTimeField(null=True)
    created_at = DateTimeField(default=now)
    last_login_at = DateTimeField(null=True)

    @property
    def role_label(self):
        return self.ROLES.get(self.role, self.role)

    @property
    def is_admin(self):
        return self.role == "admin"

    @property
    def can_edit(self):
        return self.role in ("admin", "user")

    @property
    def can_audit(self):
        """訂正削除履歴を見られるか（管理者・閲覧者）"""
        return self.role in ("admin", "viewer")


class Session(Base):
    token_hash = CharField(unique=True)
    user = ForeignKeyField(User, on_delete="CASCADE")
    csrf = CharField()
    created_at = DateTimeField(default=now)
    expires_at = DateTimeField()
    pending_2fa = BooleanField(default=False)
    ip = CharField(default="")


class Partner(Base):
    """取引先マスタ（入力補助用。Record には名前を値として保存するので、マスタを変えても過去データは変わらない）"""
    name = CharField(unique=True)
    kana = CharField(default="")
    invoice_no = CharField(default="")      # 適格請求書発行事業者 登録番号 T+13桁
    invoice_checked_at = DateTimeField(null=True)
    invoice_check_result = CharField(default="")
    note = TextField(default="")
    active = BooleanField(default=True)


class Record(Base):
    STATUS = {"draft": "未確定", "active": "保存中", "cancelled": "取り消し済み", "purged": "廃棄済み"}
    DIRECTION = {"received": "受領", "issued": "発行"}
    # 履歴（History.snapshot）に入れる＝訂正履歴の対象になる項目
    TRACKED = ["txn_date", "amount", "partner_name", "doc_type", "direction",
               "invoice_no", "doc_number", "memo", "status", "retention_until"]
    FIELD_LABELS = {"txn_date": "取引年月日", "amount": "取引金額", "partner_name": "取引先",
                    "doc_type": "書類の種類", "direction": "受領／発行", "invoice_no": "登録番号",
                    "doc_number": "書類番号", "memo": "メモ", "status": "状態",
                    "retention_until": "保存期限", "record_no": "整理番号", "created_at": "登録日時",
                    "created_by_id": "登録者ID", "confirmed_at": "確定日時", "electronic_confirmed": "電子取引確認",
                    "file_size": "原本サイズ", "original_name": "原本ファイル名", "file_mime": "原本形式",
                    "uploaded_at": "原本登録日時", "uploaded_by_id": "原本登録者ID", "file_version": "原本の版"}

    record_no = CharField(unique=True)       # 例: 2026-000123（整理番号）
    txn_date = DateField(null=True, index=True)
    amount = BigIntegerField(null=True, index=True)   # 円（税込）
    partner_name = CharField(default="", index=True)
    doc_type = CharField(default="")
    direction = CharField(default="received")
    invoice_no = CharField(default="")
    doc_number = CharField(default="")
    memo = TextField(default="")
    status = CharField(default="draft", index=True)
    electronic_confirmed = BooleanField(default=False)  # 「電子で授受したデータ」確認済み
    has_changes = BooleanField(default=False)            # 確定後に訂正・取り消しがあった
    retention_until = DateField(null=True)
    created_at = DateTimeField(default=now)
    created_by = ForeignKeyField(User, null=True, backref="+")
    confirmed_at = DateTimeField(null=True)
    updated_at = DateTimeField(default=now)

    def snapshot(self):
        d = {}
        for f in self.TRACKED:
            v = getattr(self, f)
            if isinstance(v, (dt.date, dt.datetime)):
                v = v.isoformat()
            d[f] = v
        return d

    @property
    def status_label(self):
        return self.STATUS.get(self.status, self.status)

    @property
    def direction_label(self):
        return self.DIRECTION.get(self.direction, self.direction)

    def current_file(self):
        return (FileVersion.select().where(FileVersion.record == self)
                .order_by(FileVersion.version.desc()).first())

    def files(self):
        return list(FileVersion.select().where(FileVersion.record == self).order_by(FileVersion.version.desc()))


class FileVersion(Base):
    record = ForeignKeyField(Record, backref="versions")
    version = IntegerField()
    original_name = CharField()
    stored_name = CharField()                # files/ab/cd/<sha256>
    sha256 = CharField(index=True)
    size = BigIntegerField()
    mime = CharField(default="application/octet-stream")
    uploaded_at = DateTimeField(default=now)
    uploaded_by = ForeignKeyField(User, null=True, backref="+")
    reason = CharField(default="")           # 差し替え理由
    timestamp_token = TextField(default="")  # タイムスタンプ拡張用（base64 等）
    timestamp_at = DateTimeField(null=True)
    purged = BooleanField(default=False)

    class Meta:
        indexes = ((("record", "version"), True),)


class History(Base):
    """訂正削除履歴。アプリには UPDATE/DELETE の経路が無く、SQLite ではトリガでも禁止している。"""
    ACTIONS = {"upload": "原本の登録", "confirm": "取引情報の確定", "draft_update": "確定前の入力",
               "update": "訂正", "file_replace": "原本の差し替え（新しい版）", "cancel": "取り消し（論理削除）",
               "restore": "取り消しの解除", "purge": "保存期間経過後の廃棄", "timestamp": "タイムスタンプ付与"}
    seq = IntegerField(unique=True)
    record_id = IntegerField(index=True)
    record_no = CharField(default="")
    action = CharField()
    before = TextField(default="{}")         # JSON
    after = TextField(default="{}")          # JSON（スナップショット全体）
    changed = TextField(default="[]")        # JSON 変更された項目名
    reason = TextField(default="")
    actor_id = IntegerField(null=True)
    actor_name = CharField(default="")
    at = DateTimeField(default=now)
    prev_hash = CharField()
    hash = CharField()

    @property
    def action_label(self):
        return self.ACTIONS.get(self.action, self.action)

    def before_dict(self):
        return json.loads(self.before or "{}")

    def after_dict(self):
        return json.loads(self.after or "{}")

    def changed_list(self):
        return json.loads(self.changed or "[]")


class OpLog(Base):
    seq = IntegerField(unique=True)
    at = DateTimeField(default=now)
    user_id = IntegerField(null=True)
    user_name = CharField(default="")
    ip = CharField(default="")
    action = CharField()
    target = CharField(default="")
    detail = TextField(default="")
    prev_hash = CharField()
    hash = CharField()


class MonthlyCheck(Base):
    ym = CharField(unique=True)              # 2026-09
    checked_by = ForeignKeyField(User, backref="+")
    checked_at = DateTimeField(default=now)
    comment = TextField(default="")


class PurgeRequest(Base):
    record = ForeignKeyField(Record, backref="+")
    requested_by = ForeignKeyField(User, backref="+")
    requested_at = DateTimeField(default=now)
    reason = TextField(default="")
    approved_by = ForeignKeyField(User, null=True, backref="+")
    approved_at = DateTimeField(null=True)
    state = CharField(default="pending")     # pending / done / rejected


ALL_MODELS = [Setting, User, Session, Partner, Record, FileVersion, History, OpLog,
              MonthlyCheck, PurgeRequest]

# 追記のみテーブルを DB レベルでも保護する（SQLite）。
APPEND_ONLY_SQL = """
CREATE TRIGGER IF NOT EXISTS history_no_update BEFORE UPDATE ON history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS history_no_delete BEFORE DELETE ON history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS oplog_no_update BEFORE UPDATE ON oplog
BEGIN SELECT RAISE(ABORT, 'oplog is append-only'); END;
CREATE TRIGGER IF NOT EXISTS oplog_no_delete BEFORE DELETE ON oplog
BEGIN SELECT RAISE(ABORT, 'oplog is append-only'); END;
CREATE TRIGGER IF NOT EXISTS fileversion_hash_fixed BEFORE UPDATE OF sha256, stored_name, original_name, size, version, record_id ON fileversion
BEGIN SELECT RAISE(ABORT, 'file version is immutable'); END;
CREATE TRIGGER IF NOT EXISTS fileversion_no_delete BEFORE DELETE ON fileversion
BEGIN SELECT RAISE(ABORT, 'file version is immutable'); END;
"""
# ※ これらのトリガは「うっかり・アプリ経由の改変」を止めるためのもの。DB ファイルを
#   直接編集できる人はトリガごと消せるので、最終的な検知はハッシュチェーンで行う。
