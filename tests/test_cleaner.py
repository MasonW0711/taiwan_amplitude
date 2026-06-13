"""cleaner 模組測試：日期/數值解析、股票與期貨正規化、連續盤推移、日期篩選。"""

from __future__ import annotations

import math

import pandas as pd
import pytest

from cleaner import (
    _parse_roc_date,
    _to_float,
    apply_night_session_shift,
    filter_date_range,
    normalize_futures,
    normalize_stock,
)


# ─── _parse_roc_date ───────────────────────────────────────────────────────────

def test_parse_roc_date_valid():
    assert _parse_roc_date("113/03/01") == pd.Timestamp("2024-03-01")


def test_parse_roc_date_bad_format_returns_nat():
    assert _parse_roc_date("2024-03-01") is pd.NaT
    assert _parse_roc_date("abc") is pd.NaT


def test_parse_roc_date_invalid_numbers_returns_nat():
    assert _parse_roc_date("113/13/40") is pd.NaT


# ─── _to_float ─────────────────────────────────────────────────────────────────

def test_to_float_thousands_separator():
    assert _to_float("1,234.5") == 1234.5


def test_to_float_dash_and_empty_become_nan():
    for v in ("-", "--", "", "N/A", "nan"):
        assert math.isnan(_to_float(v))


def test_to_float_plain_number():
    assert _to_float("19050") == 19050.0


# ─── normalize_stock ───────────────────────────────────────────────────────────

def test_normalize_stock_basic_and_sorted():
    raw = pd.DataFrame(
        {
            "日期": ["113/03/05", "113/03/01"],
            "最高價": ["110.0", "105.0"],
            "最低價": ["100.0", "95.0"],
            "收盤價": ["108.0", "100.0"],
        }
    )
    out = normalize_stock(raw, "2330")
    assert list(out["trade_date"]) == [pd.Timestamp("2024-03-01"), pd.Timestamp("2024-03-05")]
    assert (out["symbol"] == "2330").all()
    assert (out["session"] == "股票").all()
    assert out["high"].iloc[0] == 105.0


def test_normalize_stock_drops_unparseable_rows():
    raw = pd.DataFrame(
        {
            "日期": ["113/03/01", "壞掉"],
            "最高價": ["110.0", "-"],
            "最低價": ["100.0", "-"],
            "收盤價": ["108.0", "-"],
        }
    )
    out = normalize_stock(raw, "2330")
    assert len(out) == 1


def test_normalize_stock_empty():
    assert normalize_stock(pd.DataFrame(), "2330").empty


# ─── normalize_futures ─────────────────────────────────────────────────────────

def _futures_raw(rows):
    """rows: list of (date, month, high, low, close, volume, session)"""
    return pd.DataFrame(
        [
            {
                "交易日期": d,
                "到期月份(週別)": m,
                "最高價": h,
                "最低價": lo,
                "收盤價": c,
                "成交量": v,
                "交易時段": s,
            }
            for d, m, h, lo, c, v, s in rows
        ]
    )


def test_normalize_futures_picks_max_volume_and_excludes_spread():
    raw = _futures_raw(
        [
            ("2024/03/01", "202403", "19100", "18900", "19050", "120000", "一般"),
            ("2024/03/01", "202404", "19080", "18950", "19000", "5000", "一般"),
            ("2024/03/01", "202403/202404", "60", "40", "55", "8000", "一般"),  # 價差，須剔除
            ("2024/03/01", "202403", "19200", "19000", "19150", "30000", "盤後"),
        ]
    )
    out = normalize_futures(raw, "TX")
    day = out[out["session"] == "日盤"].iloc[0]
    assert day["high"] == 19100.0  # 取最大量近月，非價差(60)也非遠月
    assert day["low"] == 18900.0
    night = out[out["session"] == "夜盤"].iloc[0]
    assert night["high"] == 19200.0
    assert (out["symbol"] == "TX").all()
    assert len(out) == 2  # 價差列已排除


def test_normalize_futures_missing_volume_raises():
    raw = _futures_raw(
        [("2024/03/01", "202403", "19100", "18900", "19050", "120000", "一般")]
    ).drop(columns=["成交量"])
    with pytest.raises(ValueError):
        normalize_futures(raw, "TX")


def test_normalize_futures_missing_price_column_raises():
    raw = _futures_raw(
        [("2024/03/01", "202403", "19100", "18900", "19050", "120000", "一般")]
    ).drop(columns=["最高價"])
    with pytest.raises(ValueError):
        normalize_futures(raw, "TX")


def test_normalize_futures_empty():
    assert normalize_futures(pd.DataFrame(), "TX").empty


# ─── apply_night_session_shift ─────────────────────────────────────────────────

def _norm_df(rows):
    return pd.DataFrame(
        [
            {
                "trade_date": pd.Timestamp(d),
                "symbol": "TX",
                "session": s,
                "high": h,
                "low": lo,
                "close": c,
            }
            for d, s, h, lo, c in rows
        ]
    )


def test_night_session_shift_combines_and_keeps_day_close():
    df = _norm_df(
        [
            ("2024-03-01", "日盤", 100.0, 90.0, 95.0),
            ("2024-03-04", "日盤", 110.0, 100.0, 105.0),
            ("2024-03-05", "日盤", 120.0, 110.0, 115.0),
            ("2024-03-01", "夜盤", 130.0, 80.0, 96.0),   # → 03-04
            ("2024-03-04", "夜盤", 140.0, 70.0, 106.0),  # → 03-05
        ]
    )
    out = apply_night_session_shift(df).set_index("trade_date")

    # 首日無前夜盤 → 只用日盤高低
    first = out.loc[pd.Timestamp("2024-03-01")]
    assert first["high"] == 100.0 and first["low"] == 90.0 and first["close"] == 95.0

    # 03-04 = 夜盤(03-01) + 日盤(03-04)
    d4 = out.loc[pd.Timestamp("2024-03-04")]
    assert d4["high"] == 130.0 and d4["low"] == 80.0 and d4["close"] == 105.0

    d5 = out.loc[pd.Timestamp("2024-03-05")]
    assert d5["high"] == 140.0 and d5["low"] == 70.0 and d5["close"] == 115.0

    assert (out["session"] == "連續盤").all()


def test_night_session_shift_no_day_returns_empty():
    df = _norm_df([("2024-03-01", "夜盤", 130.0, 80.0, 96.0)])
    assert apply_night_session_shift(df).empty


# ─── filter_date_range ─────────────────────────────────────────────────────────

def test_filter_date_range_inclusive_bounds():
    df = _norm_df(
        [
            ("2024-03-01", "日盤", 1.0, 1.0, 1.0),
            ("2024-03-05", "日盤", 1.0, 1.0, 1.0),
            ("2024-03-10", "日盤", 1.0, 1.0, 1.0),
        ]
    )
    from datetime import date

    out = filter_date_range(df, date(2024, 3, 5), date(2024, 3, 10))
    assert list(out["trade_date"]) == [pd.Timestamp("2024-03-05"), pd.Timestamp("2024-03-10")]
