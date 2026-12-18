"""ファイル名・PDF本文から取引情報の「候補」を作る。

あくまで入力補助。確定は必ず利用者が画面で確認して行う。
外部サービス（OCR API など）は使わない。PDF のテキスト抽出は pypdf があれば使う。
"""
import datetime as dt
import re
import unicodedata

from . import hooks

DATE_PATTERNS = [
    re.compile(r"(20\d{2})[年/\-.](\d{1,2})[月/\-.](\d{1,2})日?"),
    re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)"),
    re.compile(r"令和\s*(\d{1,2}|元)\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"),
]
AMOUNT_KEYS = ["ご請求金額", "請求金額", "合計金額", "お支払金額", "お支払い金額", "領収金額",
               "税込合計", "合計", "総額", "金額", "Total", "TOTAL", "Amount"]
AMOUNT_RE = re.compile(r"[¥￥]?\s*([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{2,8})\s*円?")
INVOICE_RE = re.compile(r"T\s?(\d{13})")
CORP_RE = re.compile(r"((?:株式会社|有限会社|合同会社|一般社団法人|医療法人|社会福祉法人)\s?[^\s　、。,（(_]{1,20}|[^\s　、。,（(_]{1,20}\s?(?:株式会社|有限会社|合同会社))")
DOC_TYPE_WORDS = [("領収", "領収書"), ("請求", "請求書"), ("見積", "見積書"), ("注文", "注文書"),
                  ("発注", "注文書"), ("納品", "納品書"), ("契約", "契約書"), ("明細", "カード・口座明細"),
                  ("receipt", "領収書"), ("invoice", "請求書")]


def _norm(t: str) -> str:
    return unicodedata.normalize("NFKC", t or "")


def _date(text: str):
    for i, p in enumerate(DATE_PATTERNS):
        for m in p.finditer(text):
            try:
                if i == 2:
                    y = 1 if m.group(1) == "元" else int(m.group(1))
                    return dt.date(2018 + y, int(m.group(2)), int(m.group(3)))
                return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                continue
    return None


def _amount(text: str):
    best = None
    for key in AMOUNT_KEYS:
        for m in re.finditer(re.escape(key), text):
            tail = text[m.end(): m.end() + 40]
            a = AMOUNT_RE.search(tail)
            if a:
                return int(a.group(1).replace(",", ""))
    for a in AMOUNT_RE.finditer(text):
        if "¥" in a.group(0) or "円" in a.group(0) or "," in a.group(1):
            v = int(a.group(1).replace(",", ""))
            best = max(best or 0, v)
    return best


def pdf_text(path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        r = PdfReader(path if hasattr(path, "read") else str(path))
        return "\n".join((p.extract_text() or "") for p in r.pages[:3])[:20000]
    except Exception:
        return ""


def suggest(filename: str, path=None, mime: str = "", partners=()) -> dict:
    name = _norm(filename.rsplit(".", 1)[0])
    text = ""
    if path is not None and (mime == "application/pdf" or filename.lower().endswith(".pdf")):
        text = _norm(pdf_text(path))
    blob = name + "\n" + text
    out = {}
    d = _date(name) or _date(text)
    if d:
        out["txn_date"] = d.isoformat()
    a = _amount(text) if text else None
    if a is None:
        cands = [m.group(1) for m in re.finditer(r"(?<!\d)([1-9]\d{2,8})(?:円|yen)?(?!\d)", name.replace(",", ""))
                 if not re.fullmatch(r"20\d{6}", m.group(1))]
        if cands:
            a = int(cands[-1])
    if a is not None:
        out["amount"] = a
    inv = INVOICE_RE.search(blob)
    if inv:
        out["invoice_no"] = "T" + inv.group(1)
    for p in partners:
        if p and _norm(p) in blob:
            out["partner_name"] = p
            break
    else:
        c = CORP_RE.search(text) or CORP_RE.search(name)
        if c:
            out["partner_name"] = c.group(1).strip()
        else:  # 「日付_取引先_種類_金額」形式のファイル名
            parts = [x for x in re.split(r"[_\s]+", name) if x]
            words = [x for x in parts if not re.fullmatch(r"[\d\-./円]+", x)
                     and not any(w in x.lower() for w, _ in DOC_TYPE_WORDS)]
            if words and len(parts) >= 3:
                out["partner_name"] = words[0]
    low = blob.lower()
    for w, label in DOC_TYPE_WORDS:
        if w in low:
            out["doc_type"] = label
            break
    hooks.call("suggest", out, filename=filename, text=text)
    return out
