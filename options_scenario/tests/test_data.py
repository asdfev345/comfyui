"""가짜 yfinance 모듈을 끼워 넣어, 실패·빈 값일 때 조용히 넘어가지 않는지 검증한다."""
import datetime as dt
import math
import sys
import types
from collections import namedtuple

import pandas as pd
import pytest

from options_scenario import data

Chain = namedtuple("Chain", "calls puts underlying")


def _chain_df():
    return pd.DataFrame(
        {"contractSymbol": ["A"], "strike": [100.0], "bid": [1.0], "ask": [1.2], "lastPrice": [1.1],
         "volume": [float("nan")], "openInterest": [5], "impliedVolatility": [0.5]}
    )


class FakeTicker:
    behaviour: dict = {}

    def __init__(self, symbol):
        self.symbol = symbol
        self.b = self.behaviour.get(symbol, {})

    @property
    def options(self):
        if "options_exc" in self.b:
            raise self.b["options_exc"]
        return self.b.get("options", ())

    def option_chain(self, date):
        if "chain_exc" in self.b:
            raise self.b["chain_exc"]
        return self.b.get("chain", Chain(_chain_df(), _chain_df(), {}))

    def history(self, **kw):
        if "hist_exc" in self.b:
            raise self.b["hist_exc"]
        return self.b.get("hist", pd.DataFrame())


@pytest.fixture
def fake_yf(monkeypatch):
    mod = types.ModuleType("yfinance")
    mod.Ticker = FakeTicker
    monkeypatch.setitem(sys.modules, "yfinance", mod)
    FakeTicker.behaviour = {}
    return FakeTicker


def test_missing_yfinance(monkeypatch):
    monkeypatch.setitem(sys.modules, "yfinance", None)
    with pytest.raises(data.DataError, match="설치"):
        data.fetch_expiries("NVDA")


def test_empty_expiries_raise(fake_yf):
    fake_yf.behaviour = {"ZZZ": {"options": ()}}
    with pytest.raises(data.DataError, match="비어"):
        data.fetch_expiries("ZZZ")


def test_expiry_exception_reports_cause(fake_yf):
    fake_yf.behaviour = {"ZZZ": {"options_exc": ConnectionError("boom")}}
    with pytest.raises(data.DataError, match="ConnectionError: boom"):
        data.fetch_expiries("ZZZ")


def test_empty_chain_raises(fake_yf):
    fake_yf.behaviour = {"ZZZ": {"chain": Chain(_chain_df(), pd.DataFrame(), {})}}
    with pytest.raises(data.DataError, match="put 체인이 비어"):
        data.fetch_chain("ZZZ", dt.date(2027, 1, 15))


def test_chain_ok_and_nan_volume_is_zero(fake_yf):
    df = data.fetch_chain("ZZZ", dt.date(2027, 1, 15))
    assert set(df["kind"]) == {"call", "put"}
    assert (df["volume"] == 0).all()
    assert "impliedVolatility" not in df.columns


def test_empty_spot_raises(fake_yf):
    with pytest.raises(data.DataError, match="비어"):
        data.fetch_spot("ZZZ")


def test_irx_ok(fake_yf):
    fake_yf.behaviour = {"^IRX": {"hist": pd.DataFrame({"Close": [4.1, 4.2]}, index=pd.to_datetime(["2026-11-26", "2026-11-27"]))}}
    rq = data.fetch_risk_free()
    assert rq.warning is None
    assert rq.rate == pytest.approx(math.log1p(0.042))


def test_irx_failure_falls_back_with_warning(fake_yf):
    fake_yf.behaviour = {"^IRX": {"hist_exc": TimeoutError("slow")}}
    rq = data.fetch_risk_free()
    assert rq.rate == pytest.approx(math.log1p(0.04))
    assert rq.warning and "TimeoutError" in rq.warning
