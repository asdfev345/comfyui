import datetime as dt

import pytest

from options_scenario import market_calendar as mc

D = dt.date


def at(d: dt.date, h: int, m: int = 0) -> dt.datetime:
    return dt.datetime.combine(d, dt.time(h, m), tzinfo=mc.ET)


def test_nyse_holidays_2026():
    expected = {
        D(2026, 1, 1), D(2026, 1, 19), D(2026, 2, 16), D(2026, 4, 3), D(2026, 5, 25),
        D(2026, 6, 19), D(2026, 7, 3), D(2026, 9, 7), D(2026, 11, 26), D(2026, 12, 25),
    }
    assert mc.nyse_holidays(2026) == expected


def test_nyse_holidays_2027_observed_rules():
    hs = mc.nyse_holidays(2027)
    assert D(2027, 1, 1) in hs
    assert D(2027, 3, 26) in hs  # 성금요일
    assert D(2027, 6, 18) in hs  # 준틴스 토요일 → 금요일
    assert D(2027, 7, 5) in hs  # 독립기념일 일요일 → 월요일
    assert D(2027, 12, 24) in hs  # 성탄절 토요일 → 금요일
    assert D(2027, 12, 31) not in hs  # 2028-01-01 토요일이어도 NYSE 는 쉬지 않음


def test_early_closes():
    assert D(2026, 11, 27) in mc.early_close_days(2026)
    assert D(2026, 12, 24) in mc.early_close_days(2026)
    assert D(2026, 7, 3) not in mc.early_close_days(2026)  # 그날은 휴장
    assert mc.session_close(D(2026, 11, 27)).time() == dt.time(13, 0)
    assert mc.session_close(D(2026, 12, 1)).time() == dt.time(16, 0)


def test_trading_days_between_basic():
    fri, mon = D(2026, 12, 4), D(2026, 12, 7)
    assert mc.trading_days_between(at(fri, 16), at(mon, 16)) == pytest.approx(1.0)  # 주말은 0
    assert mc.trading_days_between(at(mon, 9, 30), at(mon, 12, 45)) == pytest.approx(0.5)
    assert mc.trading_days_between(at(fri, 20), at(mon, 9)) == 0.0
    # 추수감사절(휴장) 끼고: 수 마감 → 금(조기폐장 13:00) 마감 = 1거래일
    assert mc.trading_days_between(at(D(2026, 11, 25), 16), at(D(2026, 11, 27), 13)) == pytest.approx(1.0)


def test_minutes_before_close():
    t = mc.minutes_before_close(D(2026, 12, 4), 70)
    assert t == at(D(2026, 12, 4), 14, 50)
    # 겨울(EST): ET 14:50 = KST 다음날 04:50
    assert t.astimezone(mc.KST).strftime("%m-%d %H:%M") == "12-05 04:50"
    with pytest.raises(ValueError):
        mc.minutes_before_close(D(2026, 11, 27), 300)  # 조기폐장일 정규장은 210분
