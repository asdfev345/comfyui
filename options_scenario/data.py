"""yfinance 로 시세·옵션 체인·무위험 금리를 가져온다.

실패하거나 빈 값이 오면 DataError 로 원인을 알리고 멈춘다(조용히 넘어가지 않음).
단, 무위험 금리(^IRX)만은 요구사항대로 실패 시 4% 기본값을 쓰고 그 사실을 경고로 남긴다.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

import pandas as pd

DEFAULT_RISK_FREE = 0.04
REQUIRED_CHAIN_COLUMNS = ("strike", "bid", "ask", "lastPrice", "volume", "openInterest")

_COMMON_CAUSES = (
    "가능한 원인: 티커 오타, 상장폐지/옵션 미상장 종목, 네트워크 차단, "
    "Yahoo 쪽 일시 오류나 요청 속도 제한(잠시 뒤 재시도), yfinance 버전이 낡음(pip install -U yfinance)."
)


class DataError(RuntimeError):
    """데이터를 가져오지 못했을 때. 메시지에 원인을 담는다."""


@dataclass
class SpotQuote:
    price: float
    as_of: dt.datetime | None
    source: str


@dataclass
class RateQuote:
    rate: float  # 연속복리 연율
    source: str
    warning: str | None = None


def _yf():
    try:
        import yfinance as yf  # noqa: WPS433
    except ImportError as e:
        raise DataError(
            "yfinance 패키지가 설치돼 있지 않습니다. 'pip install yfinance' 로 설치하세요. "
            f"(원인: {e})"
        ) from e
    return yf


def _ticker(symbol: str):
    yf = _yf()
    try:
        return yf.Ticker(symbol)
    except Exception as e:  # noqa: BLE001
        raise DataError(f"{symbol} 티커 객체를 만들지 못했습니다: {type(e).__name__}: {e}") from e


def fetch_spot(symbol: str) -> SpotQuote:
    t = _ticker(symbol)
    try:
        hist = t.history(period="5d", interval="1m", prepost=False, auto_adjust=False)
    except Exception as e:  # noqa: BLE001
        raise DataError(f"{symbol} 현재가 조회 실패: {type(e).__name__}: {e}\n{_COMMON_CAUSES}") from e
    source = "Yahoo 1분봉 마지막 체결가"
    if hist is None or hist.empty or "Close" not in hist:
        try:
            hist = t.history(period="5d", interval="1d", auto_adjust=False)
        except Exception as e:  # noqa: BLE001
            raise DataError(f"{symbol} 현재가 조회 실패: {type(e).__name__}: {e}\n{_COMMON_CAUSES}") from e
        source = "Yahoo 일봉 종가 (1분봉이 비어 있어 대신 사용)"
    if hist is None or hist.empty or "Close" not in hist:
        raise DataError(f"{symbol} 현재가 데이터가 비어 있습니다.\n{_COMMON_CAUSES}")
    closes = hist["Close"].dropna()
    if closes.empty:
        raise DataError(f"{symbol} 현재가가 모두 결측값(NaN)입니다.\n{_COMMON_CAUSES}")
    price = float(closes.iloc[-1])
    if not (price > 0 and math.isfinite(price)):
        raise DataError(f"{symbol} 현재가가 비정상입니다: {price}")
    ts = closes.index[-1]
    as_of = ts.to_pydatetime() if isinstance(ts, pd.Timestamp) and ts.tzinfo is not None else None
    return SpotQuote(price=price, as_of=as_of, source=source)


def fetch_expiries(symbol: str) -> list[dt.date]:
    t = _ticker(symbol)
    try:
        raw = t.options
    except Exception as e:  # noqa: BLE001
        raise DataError(f"{symbol} 옵션 만기 목록 조회 실패: {type(e).__name__}: {e}\n{_COMMON_CAUSES}") from e
    if not raw:
        raise DataError(f"{symbol} 옵션 만기 목록이 비어 있습니다 (옵션이 없는 종목일 수 있음).\n{_COMMON_CAUSES}")
    try:
        return sorted(dt.date.fromisoformat(s) for s in raw)
    except ValueError as e:
        raise DataError(f"{symbol} 만기 날짜 형식을 해석하지 못했습니다: {raw!r}") from e


def fetch_chain(symbol: str, expiry: dt.date) -> pd.DataFrame:
    """한 만기의 콜·풋 체인을 합쳐 돌려준다. kind 열('call'/'put')과 expiry 열을 붙인다."""
    t = _ticker(symbol)
    try:
        chain = t.option_chain(expiry.isoformat())
    except Exception as e:  # noqa: BLE001
        raise DataError(
            f"{symbol} {expiry} 만기 옵션 체인 조회 실패: {type(e).__name__}: {e}\n{_COMMON_CAUSES}"
        ) from e
    frames = []
    for kind, df in (("call", chain.calls), ("put", chain.puts)):
        if df is None or df.empty:
            raise DataError(f"{symbol} {expiry} 만기 {kind} 체인이 비어 있습니다.\n{_COMMON_CAUSES}")
        missing = [c for c in REQUIRED_CHAIN_COLUMNS if c not in df.columns]
        if missing:
            raise DataError(f"{symbol} {expiry} {kind} 체인에 필요한 열이 없습니다: {missing}")
        part = df[[c for c in ("contractSymbol", *REQUIRED_CHAIN_COLUMNS) if c in df.columns]].copy()
        part["kind"] = kind
        part["expiry"] = expiry
        frames.append(part)
    out = pd.concat(frames, ignore_index=True)
    for c in ("bid", "ask", "lastPrice", "strike"):
        out[c] = pd.to_numeric(out[c], errors="coerce")
    for c in ("volume", "openInterest"):
        out[c] = pd.to_numeric(out[c], errors="coerce").fillna(0).astype(int)
    return out


def fetch_risk_free() -> RateQuote:
    """^IRX(13주 T-bill 수익률, % 단위)를 연속복리로 환산. 실패하면 4% 기본값 + 경고."""
    def fallback(reason: str) -> RateQuote:
        return RateQuote(
            rate=math.log1p(DEFAULT_RISK_FREE),
            source=f"기본값 {DEFAULT_RISK_FREE:.2%}",
            warning=f"^IRX 금리를 가져오지 못해 기본값 {DEFAULT_RISK_FREE:.0%}를 씁니다. 원인: {reason}",
        )

    try:
        t = _ticker("^IRX")
        hist = t.history(period="10d", interval="1d", auto_adjust=False)
    except DataError as e:
        return fallback(str(e))
    except Exception as e:  # noqa: BLE001
        return fallback(f"{type(e).__name__}: {e}")
    if hist is None or hist.empty or "Close" not in hist:
        return fallback("빈 데이터")
    closes = hist["Close"].dropna()
    if closes.empty:
        return fallback("모두 결측값")
    y = float(closes.iloc[-1]) / 100.0
    if not (0.0 <= y < 0.25):
        return fallback(f"비정상 값 {y:.4%}")
    day = closes.index[-1]
    day_str = day.date().isoformat() if hasattr(day, "date") else str(day)
    return RateQuote(rate=math.log1p(y), source=f"^IRX {y:.3%} ({day_str}, 연속복리로 환산)")
