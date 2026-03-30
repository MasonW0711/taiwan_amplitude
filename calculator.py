"""
calculator.py — 振幅計算模組
  - compute_amplitude : 計算每日振幅 (high - low)
  - get_session_data  : 依時段類型篩選/合併資料
  - summarize         : 計算統計摘要（最高/最低/平均振幅）
"""

from __future__ import annotations

import pandas as pd

from cleaner import apply_night_session_shift


# ─── 振幅計算 ─────────────────────────────────────────────────────────────────

def compute_amplitude(df: pd.DataFrame) -> pd.DataFrame:
    """
    新增 amplitude 欄位 = high - low（保留 2 位小數）。
    """
    if df.empty:
        result = df.copy()
        result["amplitude"] = pd.Series(dtype=float)
        return result

    result = df.copy()
    result["amplitude"] = (result["high"] - result["low"]).round(2)
    return result


# ─── 時段篩選/合併 ────────────────────────────────────────────────────────────

def get_session_data(df: pd.DataFrame, session_type: str) -> pd.DataFrame:
    """
    依 session_type 回傳對應 DataFrame：

    - '日盤'  → 直接取 session == '日盤' 的列
    - '連續盤' → 呼叫 apply_night_session_shift，合併夜盤推移後計算
    - 其他    → 原樣回傳（股票無時段概念）
    """
    if df.empty:
        return df

    if session_type == "日盤":
        return df[df["session"] == "日盤"].copy().reset_index(drop=True)

    if session_type == "連續盤":
        return apply_night_session_shift(df)

    # 股票或其他：直接回傳
    return df.copy()


# ─── 統計摘要 ─────────────────────────────────────────────────────────────────

def summarize(df: pd.DataFrame) -> dict:
    """
    計算 amplitude 欄位的統計摘要。

    回傳 dict:
        max_amp    (float | None) — 最高振幅
        min_amp    (float | None) — 最低振幅
        avg_amp    (float | None) — 平均振幅
        data_count (int)          — 有效交易日數
        max_date   (str  | None)  — 最高振幅日期
        min_date   (str  | None)  — 最低振幅日期
    """
    empty_result = {
        "max_amp":    None,
        "min_amp":    None,
        "avg_amp":    None,
        "data_count": 0,
        "max_date":   None,
        "min_date":   None,
    }

    if df.empty or "amplitude" not in df.columns:
        return empty_result

    amp = df["amplitude"].dropna()
    if amp.empty:
        return empty_result

    max_idx = amp.idxmax()
    min_idx = amp.idxmin()

    def _fmt_date(idx) -> str | None:
        try:
            d = df.loc[idx, "trade_date"]
            return pd.Timestamp(d).strftime("%Y/%m/%d")
        except Exception:
            return None

    return {
        "max_amp":    round(float(amp.max()), 2),
        "min_amp":    round(float(amp.min()), 2),
        "avg_amp":    round(float(amp.mean()), 2),
        "data_count": int(len(amp)),
        "max_date":   _fmt_date(max_idx),
        "min_date":   _fmt_date(min_idx),
    }
