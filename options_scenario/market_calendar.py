"""미국 주식시장(NYSE) 거래일 달력과 '거래일 단위' 시간 계산.

- 정규장: 09:30–16:00 ET, 조기 폐장일은 13:00 ET.
- 남은 기간은 '거래 시간이 흐른 비율'로 센다: 정규장 하루가 지나면 1거래일,
  장 마감 뒤·주말·휴장일에는 시간이 흐르지 않는다. 연 252거래일로 나눠 연 단위로 바꾼다.
- 휴장일은 규칙으로 계산한다. 국가 애도일 같은 임시 휴장은 반영하지 못한다.
"""
from __future__ import annotations

import datetime as dt
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
TRADING_DAYS_PER_YEAR = 252
OPEN_TIME = dt.time(9, 30)
CLOSE_TIME = dt.time(16, 0)
EARLY_CLOSE_TIME = dt.time(13, 0)


def _easter(year: int) -> dt.date:
    """그레고리력 부활절 (익명 알고리즘)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    first = dt.date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + dt.timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - dt.timedelta(days=1)
    return last - dt.timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d: dt.date) -> dt.date:
    if d.weekday() == 5:
        return d - dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


@lru_cache(maxsize=None)
def nyse_holidays(year: int) -> frozenset[dt.date]:
    hs: set[dt.date] = set()
    new_year = dt.date(year, 1, 1)
    if new_year.weekday() == 6:
        hs.add(new_year + dt.timedelta(days=1))
    elif new_year.weekday() < 5:
        hs.add(new_year)  # 토요일이면 NYSE 는 전날(12/31)을 쉬지 않는다
    hs.add(_nth_weekday(year, 1, 0, 3))  # 마틴 루터 킹 데이
    hs.add(_nth_weekday(year, 2, 0, 3))  # 대통령의 날
    hs.add(_easter(year) - dt.timedelta(days=2))  # 성금요일
    hs.add(_last_weekday(year, 5, 0))  # 메모리얼 데이
    if year >= 2022:
        hs.add(_observed(dt.date(year, 6, 19)))  # 준틴스
    hs.add(_observed(dt.date(year, 7, 4)))  # 독립기념일
    hs.add(_nth_weekday(year, 9, 0, 1))  # 노동절
    hs.add(_nth_weekday(year, 11, 3, 4))  # 추수감사절
    hs.add(_observed(dt.date(year, 12, 25)))  # 성탄절
    return frozenset(hs)


def is_trading_day(d: dt.date) -> bool:
    return d.weekday() < 5 and d not in nyse_holidays(d.year)


@lru_cache(maxsize=None)
def early_close_days(year: int) -> frozenset[dt.date]:
    days: set[dt.date] = set()
    jul3 = dt.date(year, 7, 3)
    if jul3.weekday() < 4 and is_trading_day(jul3):  # 월~목인 7월 3일
        days.add(jul3)
    days.add(_nth_weekday(year, 11, 3, 4) + dt.timedelta(days=1))  # 추수감사절 다음 날
    dec24 = dt.date(year, 12, 24)
    if is_trading_day(dec24):
        days.add(dec24)
    return frozenset(days)


def session_open(d: dt.date) -> dt.datetime:
    return dt.datetime.combine(d, OPEN_TIME, tzinfo=ET)


def session_close(d: dt.date) -> dt.datetime:
    t = EARLY_CLOSE_TIME if d in early_close_days(d.year) else CLOSE_TIME
    return dt.datetime.combine(d, t, tzinfo=ET)


def session_minutes(d: dt.date) -> float:
    return (session_close(d) - session_open(d)).total_seconds() / 60.0


def previous_trading_day(d: dt.date, inclusive: bool = True) -> dt.date:
    if not inclusive:
        d -= dt.timedelta(days=1)
    while not is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d


def next_trading_day(d: dt.date, inclusive: bool = True) -> dt.date:
    if not inclusive:
        d += dt.timedelta(days=1)
    while not is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


def trading_days_in(start: dt.date, end: dt.date) -> list[dt.date]:
    """start~end (양 끝 포함) 사이의 거래일 목록."""
    out = []
    d = start
    while d <= end:
        if is_trading_day(d):
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def to_et(t: dt.datetime) -> dt.datetime:
    if t.tzinfo is None:
        raise ValueError("시각에는 시간대 정보가 있어야 합니다.")
    return t.astimezone(ET)


def trading_days_between(a: dt.datetime, b: dt.datetime) -> float:
    """시각 a 에서 b 까지 흐른 '거래일' 수 (정규장 시간 비율로 계산). b <= a 이면 0."""
    a, b = to_et(a), to_et(b)
    if b <= a:
        return 0.0
    total = 0.0
    for d in trading_days_in(a.date(), b.date()):
        o, c = session_open(d), session_close(d)
        lo, hi = max(a, o), min(b, c)
        if hi > lo:
            total += (hi - lo).total_seconds() / (c - o).total_seconds()
    return total


def year_fraction(a: dt.datetime, b: dt.datetime) -> float:
    return trading_days_between(a, b) / TRADING_DAYS_PER_YEAR


def minutes_before_close(d: dt.date, minutes: float) -> dt.datetime:
    """거래일 d 의 장 마감 minutes 분 전 시각 (ET)."""
    if minutes < 0:
        raise ValueError("장 마감 전 분(minutes)은 0 이상이어야 합니다.")
    if minutes >= session_minutes(d):
        raise ValueError(f"{d} 의 정규장은 {session_minutes(d):.0f}분이라 마감 {minutes:.0f}분 전 시각이 장중이 아닙니다.")
    return session_close(d) - dt.timedelta(minutes=minutes)
