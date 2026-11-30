"""시나리오 계산의 핵심 로직. 네트워크 없이 DataFrame 만으로 동작하므로 테스트하기 쉽다.

입력 체인 DataFrame 열: expiry(date), kind('call'/'put'), strike, bid, ask, lastPrice, volume, openInterest
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import bs
from .market_calendar import (
    TRADING_DAYS_PER_YEAR,
    minutes_before_close,
    previous_trading_day,
    session_close,
    to_et,
    trading_days_in,
    year_fraction,
)

CONTRACT_MULTIPLIER = 100


@dataclass
class Scenario:
    direction: str  # 'call' 또는 'put'
    target_price: float
    target_date: dt.date  # 거래일로 보정된 날짜를 넣는다 (resolve_target_date)
    fail_price: float
    exit_minutes_before_close: float = 70.0
    vol_shift: float = 0.20  # 상대 변화: 0.2 → IV×0.8, IV×1.2
    conf: float | None = None  # 시나리오가 맞을 거라고 사용자가 믿는 확률 (없으면 기대수익률 계산 안 함)


@dataclass
class Market:
    spot: float
    rate: float  # 연속복리
    div_yield: float  # 연속 배당수익률
    now: dt.datetime  # 시간대 포함


@dataclass
class Filters:
    max_spread_pct: float = 0.20
    min_volume: int = 1
    min_open_interest: int = 10
    max_budget: float | None = None  # 1계약(100주)당 달러


# ---------------------------------------------------------------- 시각 정의

def expiry_day(expiry: dt.date) -> dt.date:
    """만기일이 휴장일로 잘못 들어온 경우 직전 거래일로 본다."""
    return previous_trading_day(expiry)


def expiry_close(expiry: dt.date) -> dt.datetime:
    return session_close(expiry_day(expiry))


def exit_time(expiry: dt.date, minutes_before: float) -> dt.datetime:
    return minutes_before_close(expiry_day(expiry), minutes_before)


def resolve_target_date(target: dt.date) -> dt.date:
    """목표 날짜가 휴장일이면 직전 거래일 마감으로 본다."""
    return previous_trading_day(target)


def scenario_time(target_day: dt.date, expiry: dt.date, exit_minutes: float) -> dt.datetime | None:
    """시나리오를 평가할 시각. 목표일이 만기일이면 청산 시각, 만기 뒤면 None."""
    eday = expiry_day(expiry)
    if target_day > eday:
        return None
    if target_day == eday:
        return exit_time(expiry, exit_minutes)
    return session_close(target_day)


# ---------------------------------------------------------------- 시세 정리 + 내재변동성

def add_quotes(chains: pd.DataFrame, now: dt.datetime) -> pd.DataFrame:
    """중간값·호가 차이·잔존기간을 붙인다. yfinance 의 impliedVolatility 열은 버린다."""
    df = chains.copy()
    if "impliedVolatility" in df.columns:
        df = df.drop(columns=["impliedVolatility"])
    df["bid"] = pd.to_numeric(df["bid"], errors="coerce")
    df["ask"] = pd.to_numeric(df["ask"], errors="coerce")
    df["mid"] = (df["bid"] + df["ask"]) / 2.0
    df["spread"] = df["ask"] - df["bid"]
    df["spread_pct"] = np.where(df["mid"] > 0, df["spread"] / df["mid"], np.nan)
    df["quote_ok"] = (df["bid"] > 0) & (df["ask"] >= df["bid"])

    t_cache = {e: year_fraction(now, expiry_close(e)) for e in df["expiry"].unique()}
    df["T"] = df["expiry"].map(t_cache).astype(float)
    df["days_left"] = df["T"] * TRADING_DAYS_PER_YEAR
    return df


def implied_spot(
    df: pd.DataFrame,
    rate: float,
    div_yield: float,
    ref_spot: float,
    n_expiries: int = 3,
    n_strikes: int = 5,
    max_spread: float = 0.10,
    min_days: float = 1.0,
) -> tuple[float, int] | None:
    """옵션 호가와 시점이 맞는 주가를 풋-콜 패리티로 역산한다.

    S = (C − P + K·e^(−rT))·e^(qT). 남은 기간 min_days 거래일 이상인 가까운 만기 n_expiries 개에서
    ref_spot 에 가까운 행사가 n_strikes 개씩 골라 중앙값을 쓴다. 쓸 수 있는 쌍이 없으면 None.
    """
    ok = df[df["quote_ok"] & (df["spread_pct"] <= max_spread) & (df["days_left"] >= min_days)]
    estimates: list[float] = []
    for expiry in sorted(ok["expiry"].unique())[:n_expiries]:
        g = ok[ok["expiry"] == expiry]
        T = float(g["T"].iloc[0])
        calls = g[g["kind"] == "call"].set_index("strike")["mid"]
        puts = g[g["kind"] == "put"].set_index("strike")["mid"]
        common = sorted(calls.index.intersection(puts.index), key=lambda k: abs(k - ref_spot))[:n_strikes]
        for k in common:
            estimates.append((calls[k] - puts[k] + k * math.exp(-rate * T)) * math.exp(div_yield * T))
    if not estimates:
        return None
    return float(np.median(estimates)), len(estimates)


def add_iv(df: pd.DataFrame, market: Market) -> pd.DataFrame:
    """내재변동성을 블랙-숄즈로 직접 역산해 iv 열로 붙인다."""
    df = df.copy()
    ivs, tvs = [], []
    for row in df.itertuples(index=False):
        if row.T > 0 and row.mid == row.mid:  # NaN 이 아닌 중간값
            lower, _ = bs.price_bounds(market.spot, row.strike, row.T, market.rate, market.div_yield, row.kind)
            tvs.append(row.mid - lower)
        else:
            tvs.append(np.nan)
        if not row.quote_ok or row.T <= 0:
            ivs.append(np.nan)
            continue
        v = bs.implied_vol(row.mid, market.spot, row.strike, row.T, market.rate, market.div_yield, row.kind)
        ivs.append(np.nan if v is None else v)
    df["iv"] = ivs
    # 시간가치 = 중간값 − 무차익 하한. 이것이 호가 차이 절반보다 작으면 IV 는 호가 잡음에 불과하다
    df["time_value"] = tvs
    df["iv_reliable"] = df["time_value"] >= df["spread"] / 2.0
    return df


def add_quotes_and_iv(chains: pd.DataFrame, market: Market) -> pd.DataFrame:
    """add_quotes + add_iv. yfinance 의 IV 는 쓰지 않는다."""
    return add_iv(add_quotes(chains, market.now), market)


# ---------------------------------------------------------------- 필터

def filter_candidates(
    df: pd.DataFrame, scenario: Scenario, filters: Filters
) -> tuple[pd.DataFrame, list[tuple[str, int]]]:
    """방향이 맞는 옵션 중 조건을 통과한 것만 남긴다.

    돌려주는 제외 목록은 (사유, 개수). 여러 사유에 걸리면 앞쪽 사유 하나로만 센다.
    """
    d = df[df["kind"] == scenario.direction].copy()
    remaining = pd.Series(True, index=d.index)
    reasons: list[tuple[str, int]] = []

    def drop(mask: pd.Series, reason: str) -> None:
        nonlocal remaining
        hit = remaining & mask.fillna(True)
        reasons.append((reason, int(hit.sum())))
        remaining = remaining & ~hit

    eday = d["expiry"].map(expiry_day)
    drop(eday < scenario.target_date, "만기가 목표 날짜보다 앞섬 (시나리오 시점에 이미 만기)")
    drop(~(d["bid"] > 0), "bid 가 0 또는 없음")
    drop(~((d["ask"] > 0) & (d["ask"] >= d["bid"])), "ask 가 없거나 bid 보다 낮음")
    drop(d["spread_pct"] > filters.max_spread_pct, f"호가 차이가 중간값의 {filters.max_spread_pct:.0%} 초과")
    drop(d["volume"] < filters.min_volume, f"거래량 {filters.min_volume} 미만")
    drop(d["openInterest"] < filters.min_open_interest, f"미결제약정 {filters.min_open_interest} 미만")
    if filters.max_budget is not None:
        drop(d["mid"] * CONTRACT_MULTIPLIER > filters.max_budget, f"1계약 비용이 예산 ${filters.max_budget:,.0f} 초과")
    drop(d["iv"].isna(), "내재변동성 역산 불가 (가격이 무차익 범위 밖)")
    drop(~d["iv_reliable"], "시간가치가 호가 차이 절반보다 작음 (IV 를 믿을 수 없음, 주로 깊은 내가격)")
    return d[remaining].copy(), reasons


# ---------------------------------------------------------------- 시나리오 평가

def expiry_breakeven(kind: str, strike: float, premium: float) -> float:
    return strike + premium if kind == bs.CALL else strike - premium


RANK_KEYS = {"multiple": "multiple", "efficiency": "efficiency", "ev": "ev_return"}


def efficiency_ratio(scen_value: float, fail_value: float, premium: float) -> float:
    """위험 대비 효율 = 시나리오 이익 ÷ |실패 시 손실|.

    실패해도 손실이 없으면(실패 시 가치 ≥ 매수가) 이익이 있을 때 +inf, 아니면 NaN.
    """
    profit = scen_value - premium
    loss = premium - fail_value
    if loss <= 1e-12:
        return math.inf if profit > 0 else math.nan
    return profit / loss


def expected_return(scen_value: float, fail_value: float, premium: float, conf: float) -> float:
    """사용자 확률 기준 기대수익률 (매수가 대비).

    [conf × (시나리오 가치 − 매수가) + (1 − conf) × (실패 시 가치 − 매수가)] ÷ 매수가
    """
    return (conf * (scen_value - premium) + (1.0 - conf) * (fail_value - premium)) / premium


def prob_profit_at_expiry(S: float, breakeven: float, T: float, r: float, iv: float, q: float, kind: str) -> float:
    """위험중립 측도에서 만기 주가가 만기 본전가를 넘을(풋은 밑돌) 확률. 옵션 자신의 IV 를 쓴다."""
    if breakeven <= 0:
        return 0.0  # 풋을 행사가보다 비싸게 산 경우: 만기에 이익 불가
    return bs.prob_itm(S, breakeven, T, r, iv, q, kind)


def evaluate(
    cands: pd.DataFrame,
    scenario: Scenario,
    market: Market,
    rank_by: str = "multiple",
    event_prob: float | None = None,
) -> pd.DataFrame:
    """후보마다 시나리오 가치·배수·효율·실패 손익·본전·확률을 계산해 rank_by 기준으로 정렬한다.

    rank_by: 'multiple'(시나리오 수익 배수) 또는 'efficiency'(위험 대비 효율).
    """
    if rank_by not in RANK_KEYS:
        raise ValueError(f"rank_by 는 {list(RANK_KEYS)} 중 하나여야 합니다: {rank_by!r}")
    conf = scenario.conf
    if conf is not None and not 0.0 <= conf <= 1.0:
        raise ValueError(f"conf 는 0~1 사이여야 합니다: {conf}")
    if rank_by == "ev" and conf is None:
        raise ValueError("기대수익률(ev) 기준으로 정렬하려면 conf(내 확률)가 필요합니다.")
    if cands.empty:
        return cands.assign(rank=pd.Series(dtype=int))
    r, q, S = market.rate, market.div_yield, market.spot
    t_scen: dict[dt.date, float] = {}
    for e in cands["expiry"].unique():
        st = scenario_time(scenario.target_date, e, scenario.exit_minutes_before_close)
        if st is None:
            raise ValueError(f"{e} 만기는 목표 날짜 이전이라 평가할 수 없습니다 (필터 누락).")
        if st <= market.now:
            raise ValueError(f"시나리오 시각 {st:%Y-%m-%d %H:%M} ET 가 이미 지났습니다.")
        t_scen[e] = year_fraction(st, expiry_close(e))

    lo_mult, hi_mult = 1.0 - scenario.vol_shift, 1.0 + scenario.vol_shift
    out = []
    for row in cands.itertuples(index=False):
        K, iv, prem, kind = row.strike, row.iv, row.mid, row.kind
        Ts = t_scen[row.expiry]
        scen_val = bs.bs_price(scenario.target_price, K, Ts, r, iv, q, kind)
        val_lo = bs.bs_price(scenario.target_price, K, Ts, r, iv * lo_mult, q, kind)
        val_hi = bs.bs_price(scenario.target_price, K, Ts, r, iv * hi_mult, q, kind)
        fail_val = bs.bs_price(scenario.fail_price, K, Ts, r, iv, q, kind)
        be = expiry_breakeven(kind, K, prem)
        out.append(
            {
                "scen_T_days": Ts * TRADING_DAYS_PER_YEAR,
                "scen_value": scen_val,
                "multiple": scen_val / prem,
                "multiple_vol_down": val_lo / prem,
                "multiple_vol_up": val_hi / prem,
                "fail_value": fail_val,
                "fail_pnl": (fail_val - prem) * CONTRACT_MULTIPLIER,
                "fail_pnl_pct": fail_val / prem - 1.0,
                "cost": prem * CONTRACT_MULTIPLIER,
                "scen_pnl": (scen_val - prem) * CONTRACT_MULTIPLIER,
                "efficiency": efficiency_ratio(scen_val, fail_val, prem),
                "breakeven_expiry": be,
                "breakeven_move_pct": be / S - 1.0,
                "prob_itm": bs.prob_itm(S, K, row.T, r, iv, q, kind),
                "prob_profit": prob_profit_at_expiry(S, be, row.T, r, iv, q, kind),
                "ev_return": expected_return(scen_val, fail_val, prem, conf) if conf is not None else np.nan,
            }
        )
    res = pd.concat([cands.reset_index(drop=True), pd.DataFrame(out)], axis=1)
    if conf is not None:
        # 내 확률과 같은 사건('목표일에 목표가 도달')의 시장 확률과 비교. 모든 옵션에 같은 값이다
        res["market_event_prob"] = np.nan if event_prob is None else event_prob
        res["conf_minus_market"] = conf - res["market_event_prob"]
        res["conf_higher"] = res["conf_minus_market"] > 0
    key = RANK_KEYS[rank_by]
    tie = "multiple" if key != "multiple" else "efficiency"
    res = res.sort_values(
        [key, tie, "openInterest"], ascending=[False, False, False], na_position="last"
    ).reset_index(drop=True)
    res.insert(0, "rank", np.arange(1, len(res) + 1))
    return res


def daily_breakevens(opt: pd.Series, scenario: Scenario, market: Market) -> pd.DataFrame:
    """오늘부터 만기 전날까지 매 거래일 마감 시점의 본전 주가 (내재변동성 유지 가정).

    마지막에 만기일 청산 시각과 만기(내재가치) 행을 덧붙인다.
    """
    r, q, S = market.rate, market.div_yield, market.spot
    K, iv, prem, kind, expiry = opt["strike"], opt["iv"], opt["mid"], opt["kind"], opt["expiry"]
    eclose = expiry_close(expiry)
    eday = expiry_day(expiry)
    today = to_et(market.now).date()
    rows = []

    def add(label_date: dt.date, when: str, t: dt.datetime) -> None:
        T = year_fraction(t, eclose)
        s = bs.solve_spot_for_value(prem, K, T, r, iv, q, kind, spot_hint=S)
        rows.append(
            {
                "date": label_date,
                "when": when,
                "days_left": T * TRADING_DAYS_PER_YEAR,
                "breakeven": s,
                "vs_spot_pct": (s / S - 1.0) if s is not None else np.nan,
            }
        )

    for d in trading_days_in(today, eday - dt.timedelta(days=1)):
        c = session_close(d)
        if c > market.now:
            add(d, f"마감 {c:%H:%M} ET", c)

    xt = exit_time(expiry, scenario.exit_minutes_before_close)
    if xt > market.now:
        add(eday, f"만기일 청산 {xt:%H:%M} ET (마감 {scenario.exit_minutes_before_close:.0f}분 전)", xt)
    be = expiry_breakeven(kind, K, prem)
    rows.append(
        {
            "date": eday,
            "when": f"만기 {eclose:%H:%M} ET (내재가치)",
            "days_left": 0.0,
            "breakeven": be if be > 0 else None,
            "vs_spot_pct": be / S - 1.0 if be > 0 else np.nan,
        }
    )
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 요약 (기간 구조·스큐·패리티)

def _usable(df: pd.DataFrame, max_spread: float) -> pd.DataFrame:
    return df[df["quote_ok"] & df["iv"].notna() & df["iv_reliable"] & (df["spread_pct"] <= max_spread)]


def _otm(df: pd.DataFrame, spot: float) -> pd.DataFrame:
    return df[((df["kind"] == "call") & (df["strike"] >= spot)) | ((df["kind"] == "put") & (df["strike"] <= spot))]


def term_structure(iv_df: pd.DataFrame, market: Market, max_spread: float, band: float = 0.05) -> pd.DataFrame:
    """만기별 ATM 부근(현재가 ±band) 외가격 옵션의 평균 IV, 그리고 풋-콜 패리티 점검."""
    S, r, q = market.spot, market.rate, market.div_yield
    rows = []
    for expiry, g in iv_df.groupby("expiry", sort=True):
        T = float(g["T"].iloc[0])
        otm = _otm(_usable(g, max_spread), S)
        near = otm[(otm["strike"] / S - 1.0).abs() <= band]
        if len(near) < 2:
            near = otm.assign(_d=(otm["strike"] - S).abs()).nsmallest(4, "_d")
        atm_iv = float(near["iv"].mean()) if len(near) else np.nan

        # 패리티: 콜·풋 모두 호가가 있는 행사가 중 현재가에 가장 가까운 것
        ok = g[g["quote_ok"]]
        calls = ok[ok["kind"] == "call"].set_index("strike")["mid"]
        puts = ok[ok["kind"] == "put"].set_index("strike")["mid"]
        common = calls.index.intersection(puts.index)
        p_strike = p_diff = np.nan
        if len(common) and T > 0:
            p_strike = float(min(common, key=lambda k: abs(k - S)))
            theo = S * math.exp(-q * T) - p_strike * math.exp(-r * T)
            p_diff = float(calls[p_strike] - puts[p_strike] - theo)
        rows.append(
            {
                "expiry": expiry,
                "days_left": T * TRADING_DAYS_PER_YEAR,
                "atm_iv": atm_iv,
                "n_used": len(near),
                "parity_strike": p_strike,
                "parity_diff": p_diff,
            }
        )
    return pd.DataFrame(rows)


def skew(
    iv_df: pd.DataFrame,
    expiry: dt.date,
    market: Market,
    max_spread: float,
    lo: float = 0.7,
    hi: float = 1.3,
    max_rows: int = 21,
) -> pd.DataFrame:
    """한 만기 안에서 행사가별 콜·풋 IV. 행사가/현재가가 [lo, hi] 안인 것만, 많으면 고르게 추린다."""
    S = market.spot
    g = _usable(iv_df[iv_df["expiry"] == expiry], max_spread)
    g = g[(g["strike"] / S >= lo) & (g["strike"] / S <= hi)]
    if g.empty:
        return pd.DataFrame(columns=["strike", "moneyness", "call_iv", "put_iv", "otm_iv"])
    piv = g.pivot_table(index="strike", columns="kind", values="iv", aggfunc="first")
    piv = piv.reindex(columns=["call", "put"])
    piv.columns = ["call_iv", "put_iv"]
    piv = piv.reset_index().sort_values("strike").reset_index(drop=True)
    piv["moneyness"] = piv["strike"] / S
    piv["otm_iv"] = np.where(piv["strike"] >= S, piv["call_iv"], piv["put_iv"])
    piv["otm_iv"] = piv["otm_iv"].fillna(piv["call_iv"]).fillna(piv["put_iv"])
    if len(piv) > max_rows:
        atm_idx = int((piv["strike"] - S).abs().idxmin())
        picks = set(np.linspace(0, len(piv) - 1, max_rows - 1).round().astype(int))
        picks.add(atm_idx)
        piv = piv.loc[sorted(picks)].reset_index(drop=True)
    return piv[["strike", "moneyness", "call_iv", "put_iv", "otm_iv"]]


# ---------------------------------------------------------------- 시나리오 사건의 시장 확률

@dataclass
class EventProbability:
    prob: float  # 위험중립 확률
    iv: float  # 사용한 변동성
    iv_expiry: dt.date  # 그 변동성을 가져온 만기
    T_days: float  # 지금 → 목표일 마감까지 거래일
    when: dt.datetime  # 사건을 보는 시각 (목표일 장 마감)


def nearest_atm_iv(ts: pd.DataFrame, target_day: dt.date) -> tuple[dt.date, float] | None:
    """기간 구조 표에서 목표일과 달력일로 가장 가까운 만기의 ATM IV. 같은 거리면 목표일 이후 만기.

    그 만기의 ATM IV 가 없으면 다음으로 가까운 만기를 쓴다. 전부 없으면 None.
    """
    valid = ts[ts["atm_iv"].notna()]
    if valid.empty:
        return None
    dist = valid["expiry"].map(lambda e: abs((e - target_day).days))
    after = valid["expiry"].map(lambda e: 0 if e >= target_day else 1)
    best = valid.assign(_d=dist, _a=after).sort_values(["_d", "_a"]).iloc[0]
    return best["expiry"], float(best["atm_iv"])


def market_event_probability(
    scenario: Scenario, market: Market, ts: pd.DataFrame
) -> EventProbability | None:
    """목표일 장 마감에 주가가 목표가 이상(풋은 이하)일 위험중립 확률.

    변동성은 목표일과 가장 가까운 만기의 등가격 IV (nearest_atm_iv). 구할 수 없으면 None.
    """
    pick = nearest_atm_iv(ts, scenario.target_date)
    if pick is None:
        return None
    expiry, iv = pick
    when = session_close(scenario.target_date)
    T = year_fraction(market.now, when)
    if T <= 0:
        return None
    p = bs.prob_itm(market.spot, scenario.target_price, T, market.rate, iv, market.div_yield, scenario.direction)
    return EventProbability(prob=p, iv=iv, iv_expiry=expiry, T_days=T * TRADING_DAYS_PER_YEAR, when=when)
