"""블랙-숄즈(연속 배당수익률 q 포함) 가격, 내재변동성 역산, 위험중립 확률.

외부 의존성 없이 표준 라이브러리 math 만 사용한다.
모든 시간 T 는 '연' 단위이며, 이 도구에서는 거래일/252 로 넣는다.
"""
from __future__ import annotations

import math

_SQRT2 = math.sqrt(2.0)
_SQRT2PI = math.sqrt(2.0 * math.pi)

CALL = "call"
PUT = "put"


def _check_kind(kind: str) -> None:
    if kind not in (CALL, PUT):
        raise ValueError(f"옵션 종류는 'call' 또는 'put' 이어야 합니다: {kind!r}")


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / _SQRT2)


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / _SQRT2PI


def d1_d2(S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0) -> tuple[float, float]:
    vol_sqrt_t = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / vol_sqrt_t
    return d1, d1 - vol_sqrt_t


def bs_price(S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0, kind: str = CALL) -> float:
    """유럽형 옵션 이론가.

    T <= 0 이면 내재가치, sigma <= 0 이면 할인된 선도 기준 내재가치를 돌려준다.
    """
    _check_kind(kind)
    if T <= 0.0:
        return max(S - K, 0.0) if kind == CALL else max(K - S, 0.0)
    disc_s = S * math.exp(-q * T)
    disc_k = K * math.exp(-r * T)
    if sigma <= 0.0 or S <= 0.0:
        return max(disc_s - disc_k, 0.0) if kind == CALL else max(disc_k - disc_s, 0.0)
    d1, d2 = d1_d2(S, K, T, r, sigma, q)
    if kind == CALL:
        return disc_s * norm_cdf(d1) - disc_k * norm_cdf(d2)
    return disc_k * norm_cdf(-d2) - disc_s * norm_cdf(-d1)


def bs_vega(S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0) -> float:
    if T <= 0.0 or sigma <= 0.0 or S <= 0.0:
        return 0.0
    d1, _ = d1_d2(S, K, T, r, sigma, q)
    return S * math.exp(-q * T) * norm_pdf(d1) * math.sqrt(T)


def price_bounds(S: float, K: float, T: float, r: float, q: float = 0.0, kind: str = CALL) -> tuple[float, float]:
    """무차익 하한·상한 (유럽형)."""
    _check_kind(kind)
    disc_s = S * math.exp(-q * T)
    disc_k = K * math.exp(-r * T)
    if kind == CALL:
        return max(disc_s - disc_k, 0.0), disc_s
    return max(disc_k - disc_s, 0.0), disc_k


def implied_vol(
    price: float,
    S: float,
    K: float,
    T: float,
    r: float,
    q: float = 0.0,
    kind: str = CALL,
    lo: float = 1e-4,
    hi: float = 5.0,
    tol: float = 1e-10,
    max_iter: int = 200,
) -> float | None:
    """시장 가격에서 내재변동성을 역산한다 (이분법으로 보호한 뉴턴법).

    가격이 무차익 범위 밖이거나 [lo, hi] 안에서 해가 없으면 None.
    """
    _check_kind(kind)
    if not (price > 0.0 and S > 0.0 and K > 0.0 and T > 0.0):
        return None
    lower, upper = price_bounds(S, K, T, r, q, kind)
    if price <= lower or price >= upper:
        return None

    def f(sig: float) -> float:
        return bs_price(S, K, T, r, sig, q, kind) - price

    a, b = lo, hi
    fa, fb = f(a), f(b)
    if fa > 0.0 or fb < 0.0:
        # 변동성 lo 에서도 비싸거나(거의 내재가치) hi 에서도 싸다 → 범위 밖
        if abs(fa) < tol:
            return a
        return None

    # Brenner-Subrahmanyam 근사로 초기값
    sig = math.sqrt(2.0 * math.pi / T) * price / S
    if not (a < sig < b):
        sig = 0.5 * (a + b)

    for _ in range(max_iter):
        fs = f(sig)
        if abs(fs) < tol:
            return sig
        if fs < 0.0:
            a = sig
        else:
            b = sig
        v = bs_vega(S, K, T, r, sig, q)
        new = sig - fs / v if v > 1e-12 else None
        if new is None or not (a < new < b):
            new = 0.5 * (a + b)
        if abs(new - sig) < 1e-12 or (b - a) < 1e-12:
            return new
        sig = new
    return sig


def prob_itm(S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0, kind: str = CALL) -> float:
    """위험중립 측도에서 만기에 내가격일 확률 N(d2) / N(-d2)."""
    _check_kind(kind)
    if T <= 0.0 or sigma <= 0.0:
        itm = S > K if kind == CALL else S < K
        return 1.0 if itm else 0.0
    _, d2 = d1_d2(S, K, T, r, sigma, q)
    return norm_cdf(d2) if kind == CALL else norm_cdf(-d2)


def solve_spot_for_value(
    target_value: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    q: float = 0.0,
    kind: str = CALL,
    spot_hint: float | None = None,
) -> float | None:
    """옵션 이론가가 target_value 가 되는 기초자산 가격을 찾는다 (이분법).

    콜은 S 에 대해 증가, 풋은 감소하므로 해는 하나뿐이다. 해가 없으면 None.
    """
    _check_kind(kind)
    if target_value <= 0.0:
        return None
    if T <= 0.0:
        return K + target_value if kind == CALL else (K - target_value if K > target_value else None)

    def g(s: float) -> float:
        return bs_price(s, K, T, r, sigma, q, kind) - target_value

    lo_s = 1e-8
    hi_s = max(spot_hint or K, K, target_value) * 2.0
    if kind == CALL:
        tries = 0
        while g(hi_s) < 0.0:
            hi_s *= 2.0
            tries += 1
            if tries > 60:
                return None
    else:
        # 풋의 최대값(S→0)은 K·e^{-rT}. 그보다 비싸게 샀으면 본전 불가
        if g(lo_s) < 0.0:
            return None
        tries = 0
        while g(hi_s) > 0.0:
            hi_s *= 2.0
            tries += 1
            if tries > 60:
                return None

    a, b = lo_s, hi_s
    for _ in range(200):
        m = 0.5 * (a + b)
        gm = g(m)
        if (gm < 0.0) == (kind == CALL):
            a = m
        else:
            b = m
        if b - a < 1e-9 * max(1.0, m):
            break
    return 0.5 * (a + b)
