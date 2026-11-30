"""네트워크 없이 '알려진 변동성'으로 만든 가짜 체인으로 전체 계산 흐름을 검증한다."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from options_scenario import analysis as an
from options_scenario import bs
from options_scenario.market_calendar import ET, year_fraction

NOW = dt.datetime(2026, 11, 30, 11, 0, tzinfo=ET)
SPOT, R, Q = 100.0, 0.04, 0.0
EXPIRIES = [dt.date(2026, 12, 18), dt.date(2027, 1, 15), dt.date(2027, 3, 19)]
STRIKES = [70, 80, 90, 95, 100, 105, 110, 120, 130]


def true_vol(expiry: dt.date, strike: float) -> float:
    # 스큐(저행사가일수록 높음) + 기간 구조
    base = {EXPIRIES[0]: 0.45, EXPIRIES[1]: 0.40, EXPIRIES[2]: 0.35}[expiry]
    return base + 0.3 * (1 - strike / SPOT) ** 2 - 0.1 * (strike / SPOT - 1)


@pytest.fixture
def market():
    return an.Market(spot=SPOT, rate=R, div_yield=Q, now=NOW)


@pytest.fixture
def chains():
    rows = []
    for e in EXPIRIES:
        T = year_fraction(NOW, an.expiry_close(e))
        for k in STRIKES:
            for kind in ("call", "put"):
                fair = bs.bs_price(SPOT, k, T, R, true_vol(e, k), Q, kind)
                half = max(0.01, fair * 0.02)
                rows.append(
                    {"expiry": e, "kind": kind, "strike": float(k), "bid": round(fair - half, 6),
                     "ask": round(fair + half, 6), "lastPrice": fair, "volume": 50, "openInterest": 500,
                     "impliedVolatility": 9.99}
                )
    return pd.DataFrame(rows)


def scen(**kw):
    base = dict(direction="call", target_price=115.0, target_date=dt.date(2027, 1, 8), fail_price=SPOT)
    base.update(kw)
    return an.Scenario(**base)


def test_iv_recovered_from_mid(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    assert "impliedVolatility" not in df.columns  # yfinance IV 는 버린다
    ok = df[df["iv"].notna()]
    assert len(ok) >= len(df) - 4  # 아주 깊은 내가격 몇 개만 빠질 수 있음
    expected = [true_vol(e, k) for e, k in zip(ok["expiry"], ok["strike"])]
    # 중간값 = 공정가 이므로 IV 가 원래 값과 같아야 함
    np.testing.assert_allclose(ok["iv"].to_numpy(), expected, rtol=1e-5, atol=1e-5)


def test_put_call_parity_on_chain(chains, market):
    ts = an.term_structure(an.add_quotes_and_iv(chains, market), market, max_spread=0.5)
    assert (ts["parity_diff"].abs() < 1e-6).all()


def test_filters_count_reasons(chains, market):
    c = chains.copy()
    jan = dt.date(2027, 1, 15)
    sel = (c["kind"] == "call") & (c["expiry"] == jan)
    c.loc[sel & (c["strike"] == 130), "bid"] = 0.0  # bid 0
    c.loc[sel & (c["strike"] == 120), "ask"] = c.loc[sel & (c["strike"] == 120), "bid"] * 2  # 넓은 호가
    c.loc[sel & (c["strike"] == 110), "volume"] = 0
    c.loc[sel & (c["strike"] == 105), "openInterest"] = 1
    df = an.add_quotes_and_iv(c, market)
    kept, reasons = an.filter_candidates(df, scen(), an.Filters(max_spread_pct=0.2, min_volume=1, min_open_interest=10))
    rd = dict(reasons)
    assert rd["만기가 목표 날짜보다 앞섬 (시나리오 시점에 이미 만기)"] == len(STRIKES)  # 12/18 만기 콜 전부
    assert rd["bid 가 0 또는 없음"] == 1
    assert rd["호가 차이가 중간값의 20% 초과"] >= 1
    assert rd["거래량 1 미만"] == 1
    assert rd["미결제약정 10 미만"] == 1
    total_calls = len(STRIKES) * len(EXPIRIES)
    assert len(kept) + sum(rd.values()) == total_calls
    assert set(kept["kind"]) == {"call"}


def test_budget_filter(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    kept, _ = an.filter_candidates(df, scen(), an.Filters(max_budget=300))
    assert (kept["mid"] * 100 <= 300).all()
    assert len(kept) > 0


def test_evaluate_scenario_math(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    s = scen()
    kept, _ = an.filter_candidates(df, s, an.Filters())
    res = an.evaluate(kept, s, market)
    assert list(res["rank"]) == list(range(1, len(res) + 1))
    assert res["multiple"].is_monotonic_decreasing
    r0 = res.iloc[0]
    # 목표일(1/8) 마감 → 만기 마감까지 남은 기간으로 직접 재계산
    Ts = year_fraction(an.session_close(s.target_date), an.expiry_close(r0["expiry"]))
    v = bs.bs_price(115.0, r0["strike"], Ts, R, r0["iv"], Q, "call")
    assert r0["multiple"] == pytest.approx(v / r0["mid"])
    assert r0["breakeven_expiry"] == pytest.approx(r0["strike"] + r0["mid"])
    # 변동성 민감도: 콜 가치는 변동성에 증가
    assert (res["multiple_vol_up"] >= res["multiple_vol_down"]).all()
    # 실패 손익 정의
    assert r0["fail_pnl"] == pytest.approx((r0["fail_value"] - r0["mid"]) * 100)


def test_target_on_expiry_uses_exit_time(chains, market):
    jan = dt.date(2027, 1, 15)
    s = scen(target_date=jan, exit_minutes_before_close=70)
    df = an.add_quotes_and_iv(chains, market)
    kept, _ = an.filter_candidates(df, s, an.Filters())
    res = an.evaluate(kept, s, market)
    jan_rows = res[res["expiry"] == jan]
    assert len(jan_rows) > 0
    # 마감 70분 전 → 남은 기간 70/390 거래일
    assert jan_rows["scen_T_days"].iloc[0] == pytest.approx(70 / 390)


def test_daily_breakevens(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    s = scen()
    kept, _ = an.filter_candidates(df, s, an.Filters())
    res = an.evaluate(kept, s, market)
    opt = res.iloc[0]
    be = an.daily_breakevens(opt, s, market)
    first = be.iloc[0]
    assert first["date"] == NOW.date()  # 11:00 이므로 오늘 마감부터
    assert be.iloc[-1]["breakeven"] == pytest.approx(opt["strike"] + opt["mid"])
    # 각 날짜의 본전가에서 옵션 가치 = 매수가
    for row in be.iloc[:-1].itertuples():
        T = row.days_left / 252
        assert bs.bs_price(row.breakeven, opt["strike"], T, R, opt["iv"], Q, "call") == pytest.approx(opt["mid"], abs=1e-6)
    # 콜은 시간이 지날수록 본전 주가가 오른다
    assert be["breakeven"].is_monotonic_increasing
    # 마지막 직전 행은 만기일 청산 시점
    assert "청산" in be.iloc[-2]["when"]


def test_put_direction(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    s = scen(direction="put", target_price=85.0, fail_price=105.0)
    kept, _ = an.filter_candidates(df, s, an.Filters())
    res = an.evaluate(kept, s, market)
    assert set(res["kind"]) == {"put"}
    r0 = res.iloc[0]
    assert r0["breakeven_expiry"] == pytest.approx(r0["strike"] - r0["mid"])
    assert (res["fail_pnl"] < 0).all()


def test_skew_and_term_structure(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    ts = an.term_structure(df, market, max_spread=0.5)
    assert list(ts["expiry"]) == EXPIRIES
    assert ts["atm_iv"].is_monotonic_decreasing  # 가짜 데이터의 기간 구조
    sk = an.skew(df, EXPIRIES[1], market, max_spread=0.5)
    assert sk["otm_iv"].iloc[0] > sk["otm_iv"].iloc[-1]  # 풋 쪽 IV 가 더 높음


def test_implied_spot_from_parity(chains, market):
    q = an.add_quotes(chains, NOW)
    # 조회 현재가가 어긋나 있어도(101.5) 호가가 가리키는 주가(100)를 찾아야 함
    s, n = an.implied_spot(q, R, Q, ref_spot=101.5)
    assert n >= 5
    assert s == pytest.approx(SPOT, abs=1e-6)


def test_implied_spot_none_without_pairs(chains, market):
    q = an.add_quotes(chains[chains["kind"] == "call"], NOW)
    assert an.implied_spot(q, R, Q, ref_spot=100.0) is None


def test_efficiency_ratio_definition():
    # 이익 6, 손실 2 → 3
    assert an.efficiency_ratio(scen_value=10.0, fail_value=2.0, premium=4.0) == pytest.approx(3.0)
    # 실패해도 손실 없음 → ∞, 이익도 없으면 NaN
    assert an.efficiency_ratio(10.0, 5.0, 4.0) == float("inf")
    assert np.isnan(an.efficiency_ratio(3.0, 5.0, 4.0))
    # 시나리오에서도 손해면 음수
    assert an.efficiency_ratio(3.0, 1.0, 4.0) == pytest.approx(-1 / 3)


def test_rank_by_efficiency(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    s = scen(fail_price=95.0)
    kept, _ = an.filter_candidates(df, s, an.Filters())
    res = an.evaluate(kept, s, market, rank_by="efficiency")
    assert res["efficiency"].is_monotonic_decreasing
    r0 = res.iloc[0]
    assert r0["efficiency"] == pytest.approx((r0["scen_value"] - r0["mid"]) / (r0["mid"] - r0["fail_value"]))
    by_mult = an.evaluate(kept, s, market, rank_by="multiple")
    assert by_mult["multiple"].is_monotonic_decreasing
    with pytest.raises(ValueError):
        an.evaluate(kept, s, market, rank_by="nope")


def test_prob_profit_vs_itm(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    for direction, tgt in (("call", 115.0), ("put", 85.0)):
        s = scen(direction=direction, target_price=tgt)
        kept, _ = an.filter_candidates(df, s, an.Filters())
        res = an.evaluate(kept, s, market)
        # 본전가는 행사가보다 불리하므로 이익확률 < 내가격확률
        assert (res["prob_profit"] < res["prob_itm"]).all()
        r0 = res.iloc[0]
        expect = bs.prob_itm(SPOT, r0["breakeven_expiry"], r0["T"], R, r0["iv"], Q, direction)
        assert r0["prob_profit"] == pytest.approx(expect)


def test_prob_profit_put_overpaid():
    assert an.prob_profit_at_expiry(100, -1.0, 0.5, 0.04, 0.3, 0.0, "put") == 0.0


def test_unreliable_iv_filtered(chains, market):
    c = chains.copy()
    jan = dt.date(2027, 1, 15)
    sel = (c["kind"] == "call") & (c["expiry"] == jan) & (c["strike"] == 70)
    T = year_fraction(NOW, an.expiry_close(jan))
    lower, _ = bs.price_bounds(SPOT, 70.0, T, R, Q, "call")
    # 시간가치 0.30 인데 호가 차이 2.00 → 제외되어야 함
    c.loc[sel, "bid"] = lower + 0.30 - 1.0
    c.loc[sel, "ask"] = lower + 0.30 + 1.0
    df = an.add_quotes_and_iv(c, market)
    row = df[sel].iloc[0]
    assert row["time_value"] == pytest.approx(0.30)
    assert not row["iv_reliable"]
    kept, reasons = an.filter_candidates(df, scen(), an.Filters(max_spread_pct=0.5))
    assert not ((kept["expiry"] == jan) & (kept["strike"] == 70)).any()
    assert any("시간가치" in r and n >= 1 for r, n in reasons)


def test_expected_return_formula():
    # conf 0.3: 0.3×(10−4) + 0.7×(1−4) = 1.8 − 2.1 = −0.3 → ÷4 = −0.075
    assert an.expected_return(10.0, 1.0, 4.0, 0.3) == pytest.approx(-0.075)
    assert an.expected_return(10.0, 1.0, 4.0, 1.0) == pytest.approx(10.0 / 4.0 - 1.0)  # = 배수 − 1
    assert an.expected_return(10.0, 1.0, 4.0, 0.0) == pytest.approx(1.0 / 4.0 - 1.0)  # = 실패 손익률


def test_rank_by_ev_and_conf_comparison(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    s = scen(fail_price=95.0, conf=0.35)
    kept, _ = an.filter_candidates(df, s, an.Filters())
    res = an.evaluate(kept, s, market, rank_by="ev", event_prob=0.2)
    assert res["ev_return"].is_monotonic_decreasing
    r0 = res.iloc[0]
    expect = (0.35 * (r0["scen_value"] - r0["mid"]) + 0.65 * (r0["fail_value"] - r0["mid"])) / r0["mid"]
    assert r0["ev_return"] == pytest.approx(expect)
    # 비교 기준은 '같은 사건'의 시장 확률 하나 (옵션별 이익확률이 아님)
    assert (res["market_event_prob"] == 0.2).all()
    np.testing.assert_allclose(res["conf_minus_market"], 0.15)
    assert res["conf_higher"].all()
    assert "prob_profit" in res.columns  # 옵션별 이익확률 열은 그대로
    # 확률 1 이면 기대수익률 = 배수 − 1, 순위도 배수 순위와 같다
    s1 = scen(fail_price=95.0, conf=1.0)
    r_ev = an.evaluate(kept, s1, market, rank_by="ev")
    np.testing.assert_allclose(r_ev["ev_return"], r_ev["multiple"] - 1.0)


def test_ev_requires_conf(chains, market):
    df = an.add_quotes_and_iv(chains, market)
    s = scen()
    kept, _ = an.filter_candidates(df, s, an.Filters())
    with pytest.raises(ValueError, match="conf"):
        an.evaluate(kept, s, market, rank_by="ev")
    res = an.evaluate(kept, s, market)  # conf 없으면 기대수익률은 계산하지 않음
    assert res["ev_return"].isna().all()
    assert "conf_higher" not in res.columns
    with pytest.raises(ValueError, match="0~1"):
        an.evaluate(kept, scen(conf=1.5), market)


def test_nearest_atm_iv_picks_closest_expiry():
    ts = pd.DataFrame(
        {"expiry": [dt.date(2026, 12, 18), dt.date(2027, 1, 8), dt.date(2027, 1, 15)],
         "atm_iv": [0.6, 0.5, 0.4]}
    )
    assert an.nearest_atm_iv(ts, dt.date(2027, 1, 7)) == (dt.date(2027, 1, 8), 0.5)
    assert an.nearest_atm_iv(ts, dt.date(2027, 1, 12)) == (dt.date(2027, 1, 15), 0.4)  # 거리 3 vs 4
    # 같은 거리면 목표일 이후 만기
    tie = pd.DataFrame({"expiry": [dt.date(2027, 1, 6), dt.date(2027, 1, 10)], "atm_iv": [0.3, 0.7]})
    assert an.nearest_atm_iv(tie, dt.date(2027, 1, 8)) == (dt.date(2027, 1, 10), 0.7)
    # 가장 가까운 만기의 IV 가 없으면 다음으로 가까운 것
    ts.loc[1, "atm_iv"] = np.nan
    assert an.nearest_atm_iv(ts, dt.date(2027, 1, 8)) == (dt.date(2027, 1, 15), 0.4)
    assert an.nearest_atm_iv(ts.assign(atm_iv=np.nan), dt.date(2027, 1, 8)) is None


@pytest.mark.parametrize("direction,target", [("call", 115.0), ("put", 85.0)])
def test_market_event_probability(chains, market, direction, target):
    df = an.add_quotes_and_iv(chains, market)
    ts = an.term_structure(df, market, max_spread=0.5)
    s = scen(direction=direction, target_price=target, target_date=dt.date(2027, 1, 14))
    ev = an.market_event_probability(s, market, ts)
    assert ev.iv_expiry == dt.date(2027, 1, 15)  # 1/14 에 가장 가까운 만기
    assert ev.when == an.session_close(dt.date(2027, 1, 14))
    T = year_fraction(NOW, ev.when)
    assert ev.T_days == pytest.approx(T * 252)
    assert ev.prob == pytest.approx(bs.prob_itm(SPOT, target, T, R, ev.iv, Q, direction))
    assert 0 < ev.prob < 0.5
    # 목표가가 현재가와 같으면 대략 반반
    s_atm = scen(direction=direction, target_price=SPOT, target_date=dt.date(2027, 1, 14))
    assert an.market_event_probability(s_atm, market, ts).prob == pytest.approx(0.5, abs=0.06)
