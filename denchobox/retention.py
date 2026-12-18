"""保存期限の計算。

前提（2026年10月時点の一般的な取扱い。個別事情は顧問税理士に確認すること）
- 個人事業主：取引年の翌年3月15日（確定申告期限）の翌日から N 年
- 法人      ：事業年度終了日の翌日から2か月（申告期限）の翌日から N 年
- N の既定は 7。欠損金の繰越控除を受ける法人などは 10 を設定する
TODO: 申告期限延長の特例（法人・1か月延長等）を設定値として持たせるか検討
保存期限は「安全側（長め）」に倒して計算する。期限を過ぎても自動では消さない。
"""
import calendar
import datetime as dt
from typing import Optional

from . import database as s


def _add_years(d: dt.date, n: int) -> dt.date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:      # 2/29
        return d.replace(year=d.year + n, day=28)


def _add_months(d: dt.date, n: int) -> dt.date:
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def filing_deadline(txn_date: dt.date) -> dt.date:
    if s.get("entity_type") == "corporation":
        fy_end_month = int(s.get("fiscal_year_end_month") or 3)
        year = txn_date.year if txn_date.month <= fy_end_month else txn_date.year + 1
        fy_end = dt.date(year, fy_end_month, calendar.monthrange(year, fy_end_month)[1])
        d = _add_months(fy_end, 2)
        return dt.date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
    return dt.date(txn_date.year + 1, 3, 15)


def retention_until(txn_date: Optional[dt.date]) -> Optional[dt.date]:
    if not txn_date:
        return None
    years = int(s.get("retention_years") or 7)
    return _add_years(filing_deadline(txn_date), years)
