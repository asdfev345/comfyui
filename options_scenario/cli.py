"""명령줄 진입점: python -m options_scenario TICKER call|put 목표가 목표날짜 [옵션]"""
from __future__ import annotations

import argparse
import datetime as dt
import math
import sys
from pathlib import Path

import pandas as pd

from . import report as rp
from .analysis import (
    Filters,
    Market,
    Scenario,
    add_iv,
    add_quotes,
    daily_breakevens,
    evaluate,
    exit_time,
    expiry_close,
    expiry_day,
    EventProbability,
    filter_candidates,
    implied_spot,
    market_event_probability,
    resolve_target_date,
    session_close,
    skew,
    term_structure,
)
from .data import DataError, fetch_chain, fetch_expiries, fetch_risk_free, fetch_spot
from .market_calendar import ET, KST

DISCLAIMER = (
    "※ 이 결과는 블랙-숄즈 모형으로 계산한 추정치입니다. 매매 추천이 아닙니다.\n"
    "  · 미국 주식옵션은 미국식(조기행사 가능)인데 유럽형 모형으로 근사했습니다.\n"
    "  · 매수가는 호가 중간값으로 가정했습니다. 실제 체결가는 보통 ask 쪽이라 수익이 더 낮습니다.\n"
    "  · 각 옵션의 현재 내재변동성이 그대로 유지된다고 가정했지만, 실제 변동성은 크게 바뀔 수 있습니다.\n"
    "  · '시장 기준 확률'은 위험중립 확률이며 실제로 일어날 확률이 아닙니다.\n"
    "  · 수수료, 세금, 환율, 휴장일 외 임시 휴장은 반영하지 않았습니다. Yahoo 시세는 지연될 수 있습니다."
)


RANK_TITLES = {"multiple": "시나리오 수익 배수", "efficiency": "위험 대비 효율", "ev": "기대수익률"}


def _parse_date(s: str) -> dt.date:
    try:
        return dt.date.fromisoformat(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"날짜는 YYYY-MM-DD 형식이어야 합니다: {s}") from e


def _parse_now(s: str) -> dt.datetime:
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"시각은 YYYY-MM-DDTHH:MM 형식이어야 합니다: {s}") from e
    return t.replace(tzinfo=ET) if t.tzinfo is None else t.astimezone(ET)


def _positive(s: str) -> float:
    v = float(s)
    if not v > 0:
        raise argparse.ArgumentTypeError(f"0보다 커야 합니다: {s}")
    return v


def build_parser() -> argparse.ArgumentParser:
    invoked = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    prog = "python -m options_scenario" if invoked in ("", "__main__.py", "-c") else invoked
    p = argparse.ArgumentParser(
        prog=prog,
        description="미국 주식옵션 시나리오 분석기: '언제까지 얼마' 시나리오에 맞춰 옵션을 비교·계산합니다 (매매 추천 아님).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("ticker", help="종목 티커 (예: NVDA)")
    p.add_argument("direction", choices=["call", "put"], help="방향")
    p.add_argument("target", type=_positive, help="목표 주가 ($)")
    p.add_argument("target_date", type=_parse_date, help="목표 날짜 YYYY-MM-DD (휴장일이면 직전 거래일 마감)")
    p.add_argument("--fail", type=_positive, default=None, help="실패 시나리오 주가 (기본: 현재가)")
    p.add_argument("--max-days", type=int, default=None, help="오늘부터 최대 며칠 뒤 만기까지 볼지 (달력일, 기본: 전부)")
    p.add_argument("--budget", type=_positive, default=None, help="1계약(100주)당 최대 예산 ($)")
    p.add_argument("--min-volume", type=int, default=1, help="최소 거래량")
    p.add_argument("--min-oi", type=int, default=10, help="최소 미결제약정")
    p.add_argument("--max-spread", type=float, default=0.20, help="허용 호가 차이 (중간값 대비 비율)")
    p.add_argument("--div-yield", type=float, default=0.0, help="연 배당수익률 (연속복리, 예: 0.005)")
    p.add_argument(
        "--spot-source", choices=["parity", "quote"], default="parity",
        help="모형에 넣을 주가: parity=옵션 호가에서 풋-콜 패리티로 역산(호가와 시점 일치), quote=조회 현재가",
    )
    p.add_argument("--rate", type=float, default=None, help="무위험 금리 직접 지정 (예: 0.043). 생략하면 ^IRX")
    p.add_argument(
        "--exit-minutes", type=float, default=70.0,
        help="만기일 청산 시점: 장 마감 몇 분 전 (국내 증권사 강제 매도 기준 기본 70분)",
    )
    p.add_argument("--vol-shift", type=float, default=0.20, help="변동성 민감도: 시나리오 시점 IV 를 ±몇 %% (상대) 바꿀지")
    p.add_argument(
        "--rank-by", choices=["multiple", "efficiency", "ev"], default="multiple",
        help=(
            "순위 기준: multiple=시나리오 수익 배수 / "
            "efficiency=시나리오 이익 ÷ |실패 시 손실| (깊은 내가격 옵션을 우대하는 경향이 있음) / "
            "ev=기대수익률, --conf 필요"
        ),
    )
    p.add_argument(
        "--conf", type=float, default=None,
        help=(
            "시나리오가 맞을 거라고 내가 믿는 확률 (0~1). 넣으면 기대수익률 = "
            "[conf×(시나리오 가치−매수가) + (1−conf)×(실패 시 가치−매수가)] ÷ 매수가 와 "
            "'내 확률 vs 시장 이익확률' 비교를 계산. 안 넣으면 둘 다 계산하지 않음"
        ),
    )
    p.add_argument("--top", type=int, default=10, help="순위 표에 보여줄 개수")
    p.add_argument("--pick", type=int, default=1, help="날짜별 본전 주가를 볼 옵션의 순위")
    p.add_argument("--skew-expiry", type=_parse_date, default=None, help="스큐를 볼 만기 (기본: 1위 옵션의 만기)")
    p.add_argument("--full-table", action="store_true", help="날짜별 본전 표를 줄이지 않고 전부 출력")
    p.add_argument("--out-dir", default="output", help="CSV 저장 폴더")
    p.add_argument("--now", type=_parse_now, default=None, help="평가 시각 고정 (ET, 예: 2026-11-30T15:00). 기본: 현재 시각")
    return p


def probability_box(
    symbol: str, scenario: Scenario, spot: float, event: EventProbability | None, conf: float | None
) -> str:
    """요약 맨 위: 내 확률 vs 같은 사건의 시장 확률, 그리고 배율."""
    op = "≥" if scenario.direction == "call" else "≤"
    move = scenario.target_price / spot - 1
    lines = []
    if event is None:
        mine = f"내 확률 {conf:.0%}" if conf is not None else "내 확률 미입력"
        lines.append(f"{mine} / 시장 확률(같은 사건) 계산 불가")
        lines.append("ATM 내재변동성을 구할 수 있는 만기가 없어 시장 확률을 계산하지 못했습니다.")
    else:
        mkt = event.prob
        if conf is None:
            lines.append(f"내 확률 미입력 / 시장 {mkt:.1%}   (--conf 로 내 확률을 넣으면 비교합니다)")
        elif mkt < 1e-4:
            lines.append(f"내 확률 {conf:.0%} / 시장 ≈ 0% → 시장은 거의 일어나지 않는다고 봄 (배율 계산 불가)")
        else:
            ratio = conf / mkt
            tail = "" if ratio >= 1 else "  (시장보다 덜 확신)"
            lines.append(
                f"내 확률 {conf:.0%} / 시장 {mkt:.1%} → 시장보다 {ratio:.1f}배 확신{tail}  [{(conf - mkt) * 100:+.1f}%p]"
            )
        lines.append(
            f"같은 사건: {event.when:%Y-%m-%d %H:%M} ET 장 마감에 {symbol} {op} {rp.money(scenario.target_price)} "
            f"({move:+.1%}, 기준 {rp.money(spot)})"
        )
        lines.append(
            f"시장 확률 = 위험중립 N(d2), 변동성 = {event.iv_expiry} 만기 ATM IV {event.iv:.1%} "
            f"(목표일과 가장 가까운 만기), 남은 {event.T_days:.1f}거래일"
        )
        lines.append("※ 위험중립 확률은 실제 확률이 아니며, 변동성 프리미엄 때문에 큰 움직임의 확률을 다소 높게 잡는 경향이 있습니다.")
    # 오른쪽 테두리는 두지 않는다: ≥·━ 같은 문자의 폭이 터미널마다 달라 줄이 어긋날 수 있음
    bar = "━" * (max(rp.disp_width(x) for x in lines) + 4)
    return "\n".join(["┏" + bar, *("┃  " + x for x in lines), "┗" + bar])


def _err(msg: str) -> None:
    print(f"\n[오류] {msg}", file=sys.stderr)


def _progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def run(args: argparse.Namespace) -> int:
    now = args.now or dt.datetime.now(ET)
    today = now.date()
    symbol = args.ticker.upper()

    if args.exit_minutes < 0:
        _err("--exit-minutes 는 0 이상이어야 합니다.")
        return 2
    if not 0 <= args.vol_shift < 1:
        _err("--vol-shift 는 0 이상 1 미만이어야 합니다.")
        return 2
    if args.conf is not None and not 0.0 <= args.conf <= 1.0:
        _err("--conf 는 0 이상 1 이하여야 합니다 (예: 0.3).")
        return 2
    if args.rank_by == "ev" and args.conf is None:
        _err("--rank-by ev 는 --conf 가 있어야 합니다 (예: --conf 0.3).")
        return 2
    if args.max_spread <= 0:
        _err("--max-spread 는 0보다 커야 합니다.")
        return 2

    target_day = resolve_target_date(args.target_date)
    if session_close(target_day) <= now:
        _err(f"목표 날짜({args.target_date}, 거래일 기준 {target_day})의 장 마감이 이미 지났습니다. 미래 날짜를 넣으세요.")
        return 2

    # ------------------------------------------------ 데이터
    try:
        _progress(f"[1/4] {symbol} 현재가 조회 중...")
        spot = fetch_spot(symbol)
        _progress("[2/4] 무위험 금리(^IRX) 조회 중...")
        if args.rate is not None:
            rate_r, rate_src, rate_warn = math.log1p(args.rate), f"직접 지정 {args.rate:.3%} (연속복리로 환산)", None
        else:
            rq = fetch_risk_free()
            rate_r, rate_src, rate_warn = rq.rate, rq.source, rq.warning
        _progress("[3/4] 옵션 만기 목록 조회 중...")
        all_exp = fetch_expiries(symbol)
        exps = [e for e in all_exp if expiry_close(e) > now]
        if args.max_days is not None:
            exps = [e for e in exps if (e - today).days <= args.max_days]
        skipped_range = len(all_exp) - len(exps)
        if not exps:
            raise DataError(f"남은 만기가 없습니다 (만기 범위 {args.max_days}일 이내). --max-days 를 늘려 보세요.")
        if not any(expiry_day(e) >= target_day for e in exps):
            raise DataError(
                f"목표 날짜 {target_day} 이후 만기가 범위 안에 없습니다. "
                f"범위 안 마지막 만기: {exps[-1]}. --max-days 를 늘리거나 목표 날짜를 당기세요."
            )
        frames = []
        for i, e in enumerate(exps, 1):
            _progress(f"[4/4] 옵션 체인 {i}/{len(exps)}: {e}")
            frames.append(fetch_chain(symbol, e))
    except DataError as e:
        _err(str(e))
        _err("데이터 문제로 중단했습니다.")
        return 2

    quotes = add_quotes(pd.concat(frames, ignore_index=True), now)
    par = implied_spot(quotes, rate_r, args.div_yield, spot.price)
    spot_warn = None
    if args.spot_source == "parity" and par is not None:
        model_spot = par[0]
        spot_note = f"옵션 호가 기준 (풋-콜 패리티 역산, {par[1]}쌍 중앙값)"
    else:
        model_spot = spot.price
        spot_note = "조회 현재가 그대로"
        if args.spot_source == "parity":
            spot_warn = "패리티 역산에 쓸 콜·풋 호가 쌍이 없어 조회 현재가를 그대로 씁니다."
    if par is not None and abs(par[0] / spot.price - 1) > 0.003:
        gap = f"옵션 호가가 가리키는 주가 {rp.money(par[0])} 와 조회 현재가가 {par[0] / spot.price - 1:+.2%} 차이"
        spot_warn = (
            f"{gap} (Yahoo 옵션 호가 15분 지연 등). "
            + ("모형에는 옵션 호가 기준 주가를 씁니다." if model_spot != spot.price
               else "--spot-source parity 를 쓰면 IV·본전가가 호가와 일관됩니다.")
        )

    fail_price = args.fail if args.fail is not None else model_spot
    market = Market(spot=model_spot, rate=rate_r, div_yield=args.div_yield, now=now)
    scenario = Scenario(
        direction=args.direction,
        target_price=args.target,
        target_date=target_day,
        fail_price=fail_price,
        exit_minutes_before_close=args.exit_minutes,
        vol_shift=args.vol_shift,
        conf=args.conf,
    )
    filters = Filters(
        max_spread_pct=args.max_spread,
        min_volume=args.min_volume,
        min_open_interest=args.min_oi,
        max_budget=args.budget,
    )

    try:
        iv_df = add_iv(quotes, market)
        ts = term_structure(iv_df, market, filters.max_spread_pct)
        event = market_event_probability(scenario, market, ts)
        cands, reasons = filter_candidates(iv_df, scenario, filters)
        ranked = evaluate(
            cands, scenario, market, rank_by=args.rank_by, event_prob=event.prob if event else None
        )
    except ValueError as e:
        _err(str(e))
        return 2

    # ------------------------------------------------ 1. 요약
    out = []
    w = out.append
    w(rp.section(f"{symbol} {args.direction.upper()} 시나리오 분석"))
    w(probability_box(symbol, scenario, model_spot, event, args.conf))
    as_of = f" (기준 {spot.as_of.astimezone(ET):%Y-%m-%d %H:%M} ET)" if spot.as_of else ""
    w(f"조회 현재가   : {rp.money(spot.price)}{as_of}  [{spot.source}]")
    w(f"모형 기준 주가: {rp.money(model_spot)}  [{spot_note}]  ← 아래 계산·'현재가 대비'의 기준")
    if spot_warn:
        w(f"  ⚠ {spot_warn}")
    w(f"평가 시각     : {now:%Y-%m-%d %H:%M} ET = {now.astimezone(KST):%Y-%m-%d %H:%M} KST")
    w(f"무위험 금리   : {rate_r:.3%} 연속복리  [{rate_src}]")
    if rate_warn:
        w(f"  ⚠ {rate_warn}")
    w(f"배당수익률    : {args.div_yield:.2%}")
    tgt_note = "" if target_day == args.target_date else f" (입력 {args.target_date} 은 휴장일 → 직전 거래일)"
    w(
        f"시나리오      : {target_day}{tgt_note} 에 {rp.money(args.target)} "
        f"({args.target / model_spot - 1:+.1%})  /  실패 시 {rp.money(fail_price)} ({fail_price / model_spot - 1:+.1%})"
    )
    w("                목표일 장 마감 시점 가치로 평가. 목표일이 만기일이면 만기일 청산 시점으로 평가.")
    if args.conf is not None:
        w(f"내 확률(conf) : {args.conf:.0%} — 시나리오 {args.conf:.0%}, 실패 {1 - args.conf:.0%} 로 기대수익률 계산")
    else:
        w("내 확률(conf) : 미입력 — 기대수익률·확률 비교는 계산하지 않음 (--conf 로 지정)")
    ex_e = next(e for e in exps if expiry_day(e) >= target_day)
    xt = exit_time(ex_e, args.exit_minutes)
    w(
        f"만기일 청산   : 장 마감 {args.exit_minutes:.0f}분 전. 예) {ex_e} 만기 → "
        f"{xt:%H:%M} ET = {xt.astimezone(KST):%m-%d %H:%M} KST"
    )
    w("                (미국 서머타임 기간엔 KST 04:50 이 마감 10분 전이라 --exit-minutes 로 조정 가능)")
    if args.direction == "call" and args.target <= model_spot:
        w("  ⚠ 콜인데 목표가가 현재가 이하입니다.")
    if args.direction == "put" and args.target >= model_spot:
        w("  ⚠ 풋인데 목표가가 현재가 이상입니다.")

    w(rp.section("1-1. 만기별 내재변동성 (기간 구조)"))
    w("ATM 부근(현재가 ±5%) 외가격 콜·풋의 직접 역산 IV 평균. 패리티 오차 = (콜중간값−풋중간값) − (S·e^(−qT) − K·e^(−rT))")
    w(
        rp.table(
            ["만기", "남은 거래일", "ATM IV", "사용 개수", "패리티 행사가", "패리티 오차", "목표일 이후"],
            [
                [
                    str(r.expiry),
                    rp.num(r.days_left, 1),
                    rp.pct(r.atm_iv),
                    str(r.n_used),
                    rp.num(r.parity_strike, 1),
                    rp.money(r.parity_diff),
                    "O" if expiry_day(r.expiry) >= target_day else "",
                ]
                for r in ts.itertuples()
            ],
            "lrrrrrc",
        )
    )
    if skipped_range:
        w(f"(이미 지났거나 --max-days 범위 밖이라 가져오지 않은 만기 {skipped_range}개)")
    w("패리티 오차가 크면 미국식 조기행사, 배당, 차입비용, 지연 호가의 영향일 수 있습니다 (--div-yield 조정 고려).")

    skew_exp = args.skew_expiry or (ranked["expiry"].iloc[0] if not ranked.empty else ex_e)
    if skew_exp not in set(iv_df["expiry"]):
        w(f"\n  ⚠ 스큐 만기 {skew_exp} 은 가져온 만기 목록에 없습니다.")
    else:
        sk = skew(iv_df, skew_exp, market, filters.max_spread_pct)
        w(rp.section(f"1-2. 행사가별 내재변동성 (스큐) — {skew_exp} 만기"))
        if sk.empty:
            w("표시할 옵션이 없습니다 (호가 차이 기준 통과 옵션 없음).")
        else:
            w(
                rp.table(
                    ["행사가", "행사가/현재가", "콜 IV", "풋 IV", "외가격 쪽 IV"],
                    [
                        [rp.num(r.strike, 1), rp.pct(r.moneyness, 0), rp.pct(r.call_iv), rp.pct(r.put_iv), rp.pct(r.otm_iv)]
                        for r in sk.itertuples()
                    ],
                )
            )

    # ------------------------------------------------ 필터 결과
    n_dir = int((iv_df["kind"] == args.direction).sum())
    w(rp.section("필터 결과"))
    w(f"{args.direction} 옵션 {n_dir}개 중 {len(cands)}개 통과, {n_dir - len(cands)}개 제외 (여러 사유면 첫 사유로 집계)")
    for reason, n in reasons:
        if n:
            w(f"  - {reason}: {n}개")

    if ranked.empty:
        w("\n조건을 통과한 옵션이 없습니다. --max-spread, --min-volume, --min-oi, --budget 을 완화해 보세요.")
        w("장 마감 뒤나 주말에는 Yahoo 가 bid/ask 를 0으로 주는 경우가 많습니다. 정규장 시간에 다시 실행해 보세요.")
        w("\n" + DISCLAIMER)
        print("\n".join(out))
        return 1

    # ------------------------------------------------ 2. 순위 표
    top = ranked.head(args.top)
    shift = f"{args.vol_shift:.0%}"
    conf = args.conf
    rank_title = RANK_TITLES[args.rank_by]
    w(rp.section(f"2. {rank_title} 순위 (상위 {len(top)}개 / 전체 {len(ranked)}개)"))
    notes = [
        "배수 = 시나리오 시점 옵션 가치 ÷ 매수가(중간값).  "
        f"IV±{shift} = 시나리오 시점 IV 를 ×{1 - args.vol_shift:.1f} / ×{1 + args.vol_shift:.1f} 했을 때의 배수.",
        "효율 = 시나리오 이익 ÷ |실패 시 손실| (손실이 없으면 ∞, 깊은 내가격 옵션을 우대하는 경향이 있음).",
    ]
    if conf is not None:
        notes.append(
            f"기대수익률 = [{conf:.0%} × (시나리오 가치 − 매수가) + {1 - conf:.0%} × (실패 시 가치 − 매수가)] ÷ 매수가."
        )
    notes.append(f"정렬 기준: {rank_title} (--rank-by 로 변경)")
    w("\n".join(notes))

    headers = ["순위", "만기", "행사가", "중간값", "호가차", "IV", "배수", f"IV−/+{shift} 배수", "효율"]
    if conf is not None:
        headers.append("기대수익률")
    headers += ["실패 시 손익(1계약)", "만기 본전가", "ITM확률", "이익확률"]
    rows = []
    for r in top.itertuples():
        row = [
            str(r.rank),
            str(r.expiry),
            rp.num(r.strike, 1),
            rp.money(r.mid),
            rp.pct(r.spread_pct),
            rp.pct(r.iv),
            rp.mult(r.multiple),
            f"{r.multiple_vol_down:.2f}/{r.multiple_vol_up:.2f}x",
            rp.ratio(r.efficiency),
        ]
        if conf is not None:
            row.append(rp.pct(r.ev_return, 0, signed=True))
        row += [
            rp.pnl(r.fail_pnl, r.fail_pnl_pct),
            f"{rp.money(r.breakeven_expiry)} ({rp.pct(r.breakeven_move_pct, signed=True)})",
            rp.pct(r.prob_itm),
            rp.pct(r.prob_profit),
        ]
        rows.append(row)
    w(rp.table(headers, rows, "rl" + "r" * (len(headers) - 2)))
    foot = [
        "ITM확률 = 만기에 내가격일 위험중립 확률 N(d2).  이익확률 = 만기 주가가 만기 본전가를 넘을(풋은 밑돌) 위험중립 확률.",
        "두 확률 모두 그 옵션의 현재 IV 를 쓴 시장 기준 값이며 실제 확률이 아닙니다. 1계약 = 100주.",
    ]
    foot.append(
        "내 확률과 비교할 '시장 확률(같은 사건)'은 옵션마다 다르지 않은 하나의 값이라 맨 위 요약에 표시했습니다 (CSV 에도 저장)."
    )
    w("\n".join(foot))

    # ------------------------------------------------ 3. 날짜별 본전
    pick = min(max(args.pick, 1), len(ranked))
    opt = ranked.iloc[pick - 1]
    be = daily_breakevens(opt, scenario, market)
    w(rp.section(f"3. 날짜별 본전 주가 — {pick}위: {opt['expiry']} {opt['strike']:g} {args.direction.upper()}"))
    w(
        f"매수가(중간값) {rp.money(opt['mid'])} × 100 = {rp.money(opt['cost'], 0)}, IV {rp.pct(opt['iv'])} 유지 가정. "
        "각 시점에 옵션 가치가 매수가와 같아지는 주가."
    )
    shown = be
    if not args.full_table and len(be) > 60:
        idx = sorted(set(range(20)) | set(range(20, len(be) - 10, 5)) | set(range(len(be) - 10, len(be))))
        shown = be.iloc[idx]
    w(
        rp.table(
            ["날짜", "시점", "만기까지 거래일", "본전 주가", "현재가 대비"],
            [
                [str(r.date), r.when, rp.num(r.days_left, 2), rp.money(r.breakeven), rp.pct(r.vs_spot_pct, signed=True)]
                for r in shown.itertuples()
            ],
            "llrrr",
        )
    )
    if len(shown) < len(be):
        w(f"(전체 {len(be)}행 중 처음 20행·이후 5거래일 간격·마지막 10행만 표시. 전체는 CSV 또는 --full-table)")

    # ------------------------------------------------ 4. CSV
    out_dir = Path(args.out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{symbol}_{args.direction}_{args.target:g}_{target_day:%Y%m%d}_{now:%Y%m%d-%H%M}"
        rank_path = out_dir / f"{stem}_ranking.csv"
        be_path = out_dir / f"{stem}_breakeven_rank{pick}.csv"
        csv_cols = {
            "rank": "순위", "expiry": "만기", "kind": "종류", "strike": "행사가", "contractSymbol": "계약코드",
            "bid": "bid", "ask": "ask", "mid": "중간값", "lastPrice": "최근체결가", "spread_pct": "호가차이비율",
            "volume": "거래량", "openInterest": "미결제약정", "days_left": "만기까지거래일", "iv": "내재변동성",
            "cost": "1계약비용", "scen_T_days": "시나리오시점_만기까지거래일", "scen_value": "시나리오가치",
            "multiple": "시나리오배수", "multiple_vol_down": f"배수_IV-{shift}", "multiple_vol_up": f"배수_IV+{shift}",
            "scen_pnl": "시나리오손익_1계약", "fail_value": "실패시가치", "fail_pnl": "실패시손익_1계약",
            "fail_pnl_pct": "실패시손익비율", "efficiency": "위험대비효율",
            "breakeven_expiry": "만기본전가", "breakeven_move_pct": "만기본전_현재가대비",
            "prob_itm": "시장기준_만기내가격확률", "prob_profit": "시장기준_만기이익확률",
            "ev_return": "기대수익률_내확률기준", "market_event_prob": "시장확률_같은사건",
            "conf_minus_market": "내확률_minus_시장확률_같은사건", "conf_higher": "내확률이_더_높음",
        }
        cols = [c for c in csv_cols if c in ranked.columns]
        ranked[cols].rename(columns=csv_cols).to_csv(rank_path, index=False, encoding="utf-8-sig")
        be.rename(
            columns={"date": "날짜", "when": "시점", "days_left": "만기까지거래일", "breakeven": "본전주가", "vs_spot_pct": "현재가대비"}
        ).to_csv(be_path, index=False, encoding="utf-8-sig")
    except OSError as e:
        _err(f"CSV 저장 실패: {e}")
        print("\n".join(out))
        return 2
    w(rp.section("4. CSV 저장"))
    w(f"순위 전체 : {rank_path}")
    w(f"본전 표   : {be_path}")

    w("\n" + DISCLAIMER)
    print("\n".join(out))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run(args)
