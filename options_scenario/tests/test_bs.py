import itertools
import math

import pytest

from options_scenario import bs

GRID_S = [50.0, 100.0, 180.0]
GRID_K = [40.0, 95.0, 100.0, 110.0, 250.0]
GRID_T = [2 / 252, 0.1, 0.5, 2.0]
GRID_R = [0.0, 0.043]
GRID_Q = [0.0, 0.02]
GRID_SIG = [0.08, 0.3, 0.6, 1.5]


@pytest.mark.parametrize("S,K,T,r,q,sig", list(itertools.product(GRID_S, GRID_K, GRID_T, GRID_R, GRID_Q, GRID_SIG)))
def test_put_call_parity(S, K, T, r, q, sig):
    c = bs.bs_price(S, K, T, r, sig, q, "call")
    p = bs.bs_price(S, K, T, r, sig, q, "put")
    assert c - p == pytest.approx(S * math.exp(-q * T) - K * math.exp(-r * T), abs=1e-9)


def test_textbook_values():
    # Hull, Options Futures and Other Derivatives 예제: S=42, K=40, r=10%, T=0.5, σ=20%
    assert bs.bs_price(42, 40, 0.5, 0.10, 0.20, 0, "call") == pytest.approx(4.76, abs=0.005)
    assert bs.bs_price(42, 40, 0.5, 0.10, 0.20, 0, "put") == pytest.approx(0.81, abs=0.005)


IV_MONEYNESS = [0.6, 0.8, 0.95, 1.0, 1.05, 1.2, 1.5]
IV_T = [5 / 252, 0.1, 0.5, 2.0]
IV_SIG = [0.1, 0.3, 0.6, 1.5]


@pytest.mark.parametrize("kind", ["call", "put"])
@pytest.mark.parametrize("m,T,r,q,sig", list(itertools.product(IV_MONEYNESS, IV_T, GRID_R, GRID_Q, IV_SIG)))
def test_implied_vol_roundtrip(kind, m, T, r, q, sig):
    S = 100.0
    K = S * m
    price = bs.bs_price(S, K, T, r, sig, q, kind)
    lower, _ = bs.price_bounds(S, K, T, r, q, kind)
    # 시간가치가 사실상 0이면(가격≈내재가치) 변동성은 수치적으로 정해지지 않으므로 건너뜀
    vega = bs.bs_vega(S, K, T, r, sig, q)
    if price - lower < 1e-6 or vega < 1e-6:
        pytest.skip("시간가치가 너무 작아 역산 불가능한 조합")
    iv = bs.implied_vol(price, S, K, T, r, q, kind)
    assert iv is not None
    assert iv == pytest.approx(sig, rel=1e-6, abs=1e-6)
    assert bs.bs_price(S, K, T, r, iv, q, kind) == pytest.approx(price, abs=1e-8)


def test_implied_vol_rejects_arbitrage_prices():
    # 내재가치보다 싼 콜, 주가보다 비싼 콜 → None
    assert bs.implied_vol(1.0, 100, 90, 0.5, 0.0, 0.0, "call") is None
    assert bs.implied_vol(101.0, 100, 90, 0.5, 0.0, 0.0, "call") is None
    assert bs.implied_vol(0.0, 100, 90, 0.5, 0.0, 0.0, "call") is None


def test_prob_itm_bounds_and_symmetry():
    p_call = bs.prob_itm(100, 100, 0.5, 0.03, 0.3, 0, "call")
    p_put = bs.prob_itm(100, 100, 0.5, 0.03, 0.3, 0, "put")
    assert 0 < p_call < 1
    assert p_call + p_put == pytest.approx(1.0)
    assert bs.prob_itm(100, 50, 0.5, 0.03, 0.3, 0, "call") > 0.99


@pytest.mark.parametrize("kind", ["call", "put"])
@pytest.mark.parametrize("T", [0.0, 1 / 252, 0.25, 1.0])
def test_solve_spot_for_value(kind, T):
    K, r, sig, prem = 100.0, 0.04, 0.4, 5.0
    s = bs.solve_spot_for_value(prem, K, T, r, sig, 0.0, kind, spot_hint=100)
    assert s is not None
    assert bs.bs_price(s, K, T, r, sig, 0.0, kind) == pytest.approx(prem, abs=1e-6)


def test_solve_spot_for_value_put_impossible():
    # 풋 최대가치(K·e^{-rT}) 보다 비싸게 산 경우
    assert bs.solve_spot_for_value(120.0, 100.0, 0.5, 0.04, 0.3, 0.0, "put") is None
