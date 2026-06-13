"""calculator 模組測試：振幅計算、時段篩選、統計摘要。"""

from __future__ import annotations

import math

import pandas as pd

from calculator import compute_amplitude, get_session_data, summarize


def _make_df(rows):
    """rows: list of (trade_date_str, session, high, low, close)"""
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


# ─── compute_amplitude ───────────────────────────────────────────────────────

def test_compute_amplitude_basic():
    df = _make_df([("2024-03-01", "日盤", 110.0, 100.5, 105.0)])
    out = compute_amplitude(df)
    assert out["amplitude"].iloc[0] == 9.5


def test_compute_amplitude_zero_when_high_equals_low():
    df = _make_df([("2024-03-01", "日盤", 100.0, 100.0, 100.0)])
    out = compute_amplitude(df)
    assert out["amplitude"].iloc[0] == 0.0


def test_compute_amplitude_empty_df_has_amplitude_column():
    df = _make_df([]).iloc[0:0]
    out = compute_amplitude(df)
    assert "amplitude" in out.columns
    assert out.empty


def test_compute_amplitude_rounds_to_two_decimals():
    df = _make_df([("2024-03-01", "日盤", 100.123, 100.0, 100.0)])
    out = compute_amplitude(df)
    assert out["amplitude"].iloc[0] == 0.12


# ─── summarize ───────────────────────────────────────────────────────────────

def test_summarize_empty_returns_none_structure():
    res = summarize(pd.DataFrame())
    assert res["max_amp"] is None
    assert res["data_count"] == 0


def test_summarize_all_nan_amplitude():
    df = _make_df([("2024-03-01", "日盤", 100.0, 100.0, 100.0)])
    df["amplitude"] = float("nan")
    res = summarize(df)
    assert res["data_count"] == 0
    assert res["avg_amp"] is None


def test_summarize_values_and_dates():
    df = compute_amplitude(
        _make_df(
            [
                ("2024-03-01", "日盤", 110.0, 100.0, 105.0),  # amp 10
                ("2024-03-02", "日盤", 103.0, 100.0, 101.0),  # amp 3
                ("2024-03-03", "日盤", 120.0, 100.0, 110.0),  # amp 20
            ]
        )
    )
    res = summarize(df)
    assert res["max_amp"] == 20.0
    assert res["min_amp"] == 3.0
    assert math.isclose(res["avg_amp"], 11.0)
    assert res["data_count"] == 3
    assert res["max_date"] == "2024/03/03"
    assert res["min_date"] == "2024/03/02"


# ─── get_session_data ──────────────────────────────────────────────────────────

def test_get_session_data_day_only_filters_day():
    df = _make_df(
        [
            ("2024-03-01", "日盤", 110.0, 100.0, 105.0),
            ("2024-03-01", "夜盤", 115.0, 95.0, 105.0),
        ]
    )
    out = get_session_data(df, "日盤")
    assert (out["session"] == "日盤").all()
    assert len(out) == 1


def test_get_session_data_continuous_delegates():
    df = _make_df(
        [
            ("2024-03-01", "日盤", 110.0, 100.0, 105.0),
            ("2024-03-04", "日盤", 120.0, 110.0, 115.0),
            ("2024-03-01", "夜盤", 130.0, 90.0, 105.0),  # 推移至 03-04
        ]
    )
    out = get_session_data(df, "連續盤")
    assert (out["session"] == "連續盤").all()
    row = out[out["trade_date"] == pd.Timestamp("2024-03-04")].iloc[0]
    assert row["high"] == 130.0  # max(120, 130)
    assert row["low"] == 90.0    # min(110, 90)
    assert row["close"] == 115.0  # 日盤收盤
