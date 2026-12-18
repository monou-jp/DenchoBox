"""デモ用サンプルデータ（公開デモサイト・動作確認・マニュアル用画面キャプチャに使う）。"""
import datetime as dt
import io
import random
import struct
import zlib

from . import database as s, security, services
from .models import Partner, User

DEMO_USERS = [
    ("demo", "デモ 事業者", "admin", "demo-pass-2026"),
    ("keiri", "経理 花子", "user", "keiri-pass-2026"),
    ("zeirishi", "顧問 税理士", "viewer", "zeirishi-pass-2026"),
    ("sato", "佐藤 美咲", "user", "demo-pass-2026"),
    ("yamaguchi", "山口 由美", "user", "demo-pass-2026"),
    ("hasegawa", "長谷川 恵子", "user", "demo-pass-2026"),
    ("nakamura", "中村 博文", "user", "demo-pass-2026"),
    ("kinoshita", "木下 健", "admin", "demo-pass-2026"),
    ("matsumoto", "松本 隆", "viewer", "demo-pass-2026"),
]

DEMO_ACCOUNTS = [
    {
        "login": "sato",
        "name": "佐藤 美咲",
        "role": "user",
        "title": "経理担当（一般ユーザー）",
        "initial": "佐",
        "bg": "#5c3b93",
    },
    {
        "login": "yamaguchi",
        "name": "山口 由美",
        "role": "user",
        "title": "購買担当（一般ユーザー）",
        "initial": "山",
        "bg": "#2b5c8f",
    },
    {
        "login": "hasegawa",
        "name": "長谷川 恵子",
        "role": "user",
        "title": "営業担当（一般ユーザー）",
        "initial": "長",
        "bg": "#217887",
    },
    {
        "login": "nakamura",
        "name": "中村 博文",
        "role": "user",
        "title": "総務担当（一般ユーザー）",
        "initial": "中",
        "bg": "#6a2e8c",
    },
    {
        "login": "kinoshita",
        "name": "木下 健",
        "role": "admin",
        "title": "システム管理者(管理画面)",
        "initial": "木",
        "bg": "#2c6496",
    },
    {
        "login": "matsumoto",
        "name": "松本 隆",
        "role": "viewer",
        "title": "顧問税理士（閲覧者）",
        "initial": "松",
        "bg": "#438238",
    },
]

PARTNERS = [("株式会社サンプル商事", "サンプルショウジ", "T9234567890123"),
            ("丹波ネットサービス株式会社", "タンバネットサービス", ""),
            ("篠山クラウド合同会社", "ササヤマクラウド", ""),
            ("オンラインストアA", "オンラインストアエー", ""),
            ("株式会社黒豆デザイン", "クロマメデザイン", "")]


def pdf_bytes(lines):
    """外部ライブラリなしで、テキスト入りの1ページPDFを作る（ASCIIのみ）。"""
    content = "BT /F1 14 Tf 60 780 Td 20 TL " + " ".join(
        f"({l.replace('(', '[').replace(')', ']')}) Tj T*" for l in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def png_bytes(w=320, h=420, seed=0):
    """レシート風の簡単な画像（灰色の線）。"""
    rnd = random.Random(seed)
    rows = []
    for y in range(h):
        line_y = (y // 22) % 2 == 0 and 40 < y < h - 40 and y % 22 < 6
        width = rnd.randint(120, 260) if line_y else 0
        row = bytearray([0])
        for x in range(w):
            c = 200 if (line_y and 30 < x < 30 + width) else 252
            row += bytes([c, c, c])
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def seed(n_months=4):
    from .models import Record
    if User.select().exists() or Record.select().exists() or s.get_bool("setup_done"):
        raise RuntimeError("デモ投入は空のデータベース専用です")
    s.put("demo_seeded", True)
    for login, name, role, pw in DEMO_USERS:
        if not User.select().where(User.login == login).exists():
            User.create(login=login, name=name, role=role, password_hash=security.hash_password(pw))
    s.put("business_name", "門王デモ商店")
    s.put("representative", "門王 太郎")
    s.put("setup_done", "1")
    for name, kana, inv in PARTNERS:
        Partner.get_or_create(name=name, defaults={"kana": kana, "invoice_no": inv})
    admin = User.get(User.login == "demo")
    keiri = User.get(User.login == "keiri")
    rnd = random.Random(42)
    today = dt.date.today()
    items = []
    for m in range(n_months, 0, -1):
        base = (today.replace(day=1) - dt.timedelta(days=28 * m)).replace(day=1)
        items += [
            (base.replace(day=5), "株式会社サンプル商事", "請求書", rnd.choice([33000, 55000, 110000]), "received", "pdf"),
            (base.replace(day=12), "丹波ネットサービス株式会社", "請求書", 5500, "received", "pdf"),
            (base.replace(day=18), "オンラインストアA", "領収書", rnd.randint(8, 60) * 110, "received", "png"),
            (base.replace(day=25), "株式会社黒豆デザイン", "請求書", rnd.choice([88000, 132000]), "issued", "pdf"),
        ]
    items.append((today.replace(day=1), "篠山クラウド合同会社", "カード・口座明細", 16280, "received", "csv"))
    for i, (d, partner, dtype, amount, direction, kind) in enumerate(items):
        fname = f"{d:%Y%m%d}_{partner}_{dtype}_{amount}.{kind}"
        if kind == "pdf":
            data = pdf_bytes(["INVOICE" if dtype == "請求書" else "DOCUMENT", f"Date: {d:%Y/%m/%d}",
                              f"Total: JPY {amount:,}", "Registration No. T9234567890123", "", "DenchoBox demo data"])
        elif kind == "png":
            data = png_bytes(seed=i)
        else:
            data = ("﻿利用日,利用先,金額\n" + "\n".join(
                f"{d:%Y/%m}/{k+3:02d},クラウド利用料{k+1},{v}" for k, v in enumerate([5500, 3300, 7480]))).encode("utf-8")
        user = keiri if i % 2 else admin
        rec = services.upload(io.BytesIO(data), fname, user, electronic_confirmed=True)
        services.confirm(rec, {"txn_date": d, "amount": amount, "partner_name": partner, "doc_type": dtype,
                               "direction": direction,
                               "invoice_no": "T9234567890123" if partner == "株式会社サンプル商事" else ""}, user)
    # 訂正・取り消しの例
    recs = list(Record.select().where(Record.status == "active").order_by(Record.id))
    if len(recs) > 3:
        services.update(recs[1], {"amount": 6600, "memo": "プラン変更後の金額"}, admin, "取引先からの訂正依頼")
        services.cancel(recs[3], admin, "重複登録の取り消し")
    # 未確定（入力待ち）の例
    services.upload(io.BytesIO(pdf_bytes(["RECEIPT", f"Date: {today:%Y/%m/%d}", "Total: JPY 4,400"])),
                    f"{today:%Y%m%d}_receipt_4400.pdf", keiri, electronic_confirmed=True)
