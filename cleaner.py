"""
cleaner.py — 資料清理模組
  - normalize_stock    : 將 TWSE 原始 DataFrame 正規化為統一欄位
  - normalize_futures  : 將 TAIFEX 原始 DataFrame 正規化，並選出近月合約
  - apply_night_session_shift : 連續盤夜盤日期推移至次一交易日，合併 OHLC
  - filter_date_range  : 依日期區間篩選
"""

from __future__ import annotations

import pandas as pd

from config import TAIFEX_DAY_SESSION, TAIFEX_NIGHT_SESSION

# ─── 統一欄位定義 ──────────────────────────────────────────────────────────────
# trade_date (datetime64), symbol (str), session (str),
# high (float), low (float), close (float)

UNIFIED_COLS = ["trade_date", "symbol", "session", "high", "low", "close"]


# ─── 內部工具函式 ─────────────────────────────────────────────────────────────

def _parse_roc_date(value: str) -> pd.Timestamp | pd.NaT:  # type: ignore[return]
    """將民國年日期字串（如 '112/01/03'）轉換為 pd.Timestamp。"""
    s = str(value).strip()
    parts = s.split("/")
    if len(parts) != 3:
        return pd.NaT  # type: ignore[return-value]
    try:
        year  = int(parts[0]) + 1911
        month = int(parts[1])
        day   = int(parts[2])
        return pd.Timestamp(year=year, month=month, day=day)
    except (ValueError, OverflowError):
        return pd.NaT  # type: ignore[return-value]


def _to_float(value) -> float:
    """
    將含千分位逗號或 '-' 的字串轉為 float。
    無法轉換時回傳 NaN。
    """
    s = str(value).replace(",", "").strip()
    if s in {"-", "--", "---", "", "nan", "NaN", "N/A"}:
        return float("nan")
    try:
        return float(s)
    except ValueError:
        return float("nan")


def _empty_unified() -> pd.DataFrame:
    return pd.DataFrame(columns=UNIFIED_COLS)


# ─── 股票正規化 ───────────────────────────────────────────────────────────────

def normalize_stock(raw_df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """
    將 TWSE 原始 DataFrame 正規化。

    TWSE 欄位（民國年）：日期、最高價、最低價、收盤價
    輸出統一欄位：trade_date, symbol, session, high, low, close
    """
    if raw_df.empty:
        return _empty_unified()

    df = raw_df.copy()

    # 解析民國年日期
    df["trade_date"] = df["日期"].apply(_parse_roc_date)
    df["symbol"]  = symbol.upper()
    df["session"] = "股票"
    df["high"]    = df["最高價"].apply(_to_float)
    df["low"]     = df["最低價"].apply(_to_float)
    df["close"]   = df["收盤價"].apply(_to_float)

    result = df[UNIFIED_COLS].copy()
    result = result.dropna(subset=["trade_date", "high", "low", "close"])
    result = result.sort_values("trade_date").reset_index(drop=True)
    return result


# ─── 期貨正規化 ───────────────────────────────────────────────────────────────

# 可能出現的 TAIFEX 欄位名稱（因版本或商品略有不同）
_TAIFEX_COL_ALIASES: dict[str, list[str]] = {
    "trade_date_raw": ["交易日期"],
    "month_raw":      ["到期月份(週別)", "到期月份"],
    "high_raw":       ["最高價"],
    "low_raw":        ["最低價"],
    "close_raw":      ["收盤價"],
    "volume_raw":     ["成交量", "成交量(口數)"],
    "session_raw":    ["交易時段"],
}


def _find_column(df: pd.DataFrame, aliases: list[str]) -> str | None:
    for name in aliases:
        if name in df.columns:
            return name
    return None


def normalize_futures(raw_df: pd.DataFrame, product: str) -> pd.DataFrame:
    """
    將 TAIFEX 原始 DataFrame 正規化。

    - 自動對應欄位名稱（處理細微差異）
    - 依「最高成交量」選出每個（日期+時段）的近月合約
    - 輸出統一欄位：trade_date, symbol, session, high, low, close
    """
    if raw_df.empty:
        return _empty_unified()

    df = raw_df.copy()

    # —— 欄位對應 ——
    rename_map: dict[str, str] = {}
    for target, aliases in _TAIFEX_COL_ALIASES.items():
        found = _find_column(df, aliases)
        if found:
            rename_map[found] = target

    df = df.rename(columns=rename_map)

    # 確認必要欄位存在
    for required in ["trade_date_raw", "high_raw", "low_raw", "close_raw"]:
        if required not in df.columns:
            raise ValueError(
                f"TAIFEX 資料缺少必要欄位（{required}），請確認下載格式是否正確"
            )

    # —— 日期解析（TAIFEX 使用西元 YYYY/MM/DD）——
    df["trade_date"] = pd.to_datetime(
        df["trade_date_raw"].astype(str).str.strip(),
        format="%Y/%m/%d",
        errors="coerce",
    )
    df = df.dropna(subset=["trade_date"])

    # —— 價格解析 ——
    df["high"]  = df["high_raw"].apply(_to_float)
    df["low"]   = df["low_raw"].apply(_to_float)
    df["close"] = df["close_raw"].apply(_to_float)
    df = df.dropna(subset=["high", "low", "close"])

    # —— 排除價差/組合契約 ——
    # TAIFEX 下載含「跨月價差」契約（到期月份如 '202506/202509'），其高低價為
    # 價差而非真實點位，若被選為近月會造成振幅嚴重失真，須先剔除。
    if "month_raw" in df.columns:
        is_spread = df["month_raw"].astype(str).str.contains("/", na=False)
        df = df[~is_spread]

    # —— 成交量（近月選取用）——
    # 近月合約以「同日同時段成交量最大者」判定；缺成交量欄位時無法可靠判斷，
    # 寧可明確報錯也不要靜默任取某月合約（可能取到遠月，振幅失真）。
    if "volume_raw" not in df.columns:
        raise ValueError(
            "TAIFEX 資料缺少成交量欄位，無法判定近月合約，請確認下載格式是否正確"
        )
    df["volume"] = df["volume_raw"].apply(_to_float).fillna(0)

    # —— 交易時段 ——
    if "session_raw" in df.columns:
        raw_session = df["session_raw"].astype(str).str.strip()
    else:
        raw_session = pd.Series(TAIFEX_DAY_SESSION, index=df.index)

    df["session"] = raw_session.map(
        {TAIFEX_DAY_SESSION: "日盤", TAIFEX_NIGHT_SESSION: "夜盤"}
    ).fillna("日盤")

    # —— 近月合約選取：同(日期+時段)中，取成交量最大者 ——
    if not df.empty:
        group_keys = ["trade_date", "session"]
        idx = df.groupby(group_keys)["volume"].idxmax()
        df = df.loc[idx.dropna()].copy()

    df["symbol"] = product

    result = df[UNIFIED_COLS].copy()
    result = result.sort_values(["trade_date", "session"]).reset_index(drop=True)
    return result


# ─── 連續盤：夜盤日期推移 ─────────────────────────────────────────────────────

def apply_night_session_shift(df: pd.DataFrame) -> pd.DataFrame:
    """
    連續盤定義：
        T 日連續盤 = 前一交易日夜盤（T-1 15:00 ~ T 05:00）+ T 日日盤（08:45~13:45）
        high  = max(夜盤高, 日盤高)
        low   = min(夜盤低, 日盤低)
        close = T 日日盤收盤價（官方定義）

    - 夜盤 date 推移邏輯：以日盤交易日清單作為基準
    - 無法對應（序列末尾）的夜盤資料捨棄

    參數:
        df: normalize_futures 輸出，含 '日盤' 與 '夜盤' rows

    回傳:
        以 trade_date 為主鍵、session='連續盤' 的日 DataFrame
    """
    if df.empty:
        return _empty_unified()

    day_df   = df[df["session"] == "日盤"].copy()
    night_df = df[df["session"] == "夜盤"].copy()

    if day_df.empty:
        return _empty_unified()

    # 日盤交易日清單（排序）
    trading_days = sorted(day_df["trade_date"].unique())

    # 建立「前一交易日 → 次一交易日」映射（夜盤推移用）
    # 即：在 T-1 產生的夜盤，其日期推移至 T
    next_day_map: dict = {
        trading_days[i - 1]: trading_days[i]
        for i in range(1, len(trading_days))
    }

    # 推移夜盤日期
    if not night_df.empty:
        night_df = night_df.copy()
        night_df["trade_date"] = night_df["trade_date"].map(next_day_map)
        night_df = night_df.dropna(subset=["trade_date"])  # 無對應 → 捨棄

    # 合併日盤 + 推移後夜盤
    combined = pd.concat([day_df, night_df], ignore_index=True)

    # 各日期日盤收盤價
    day_close: dict = (
        day_df.set_index("trade_date")["close"].to_dict()
    )
    symbol_val = df["symbol"].iloc[0] if len(df) > 0 else ""

    # 計算連續盤 high/low，保留日盤 close
    grouped = (
        combined.groupby("trade_date")
        .agg(high=("high", "max"), low=("low", "min"))
        .reset_index()
    )
    grouped["close"]  = grouped["trade_date"].map(day_close)
    grouped["symbol"] = symbol_val
    grouped["session"] = "連續盤"

    # 只保留有日盤資料的日期（排除無法計算 close 的邊緣 case）
    grouped = grouped.dropna(subset=["close"])
    grouped = grouped[grouped["trade_date"].isin(trading_days)]
    grouped = grouped.sort_values("trade_date").reset_index(drop=True)

    return grouped[UNIFIED_COLS]


# ─── 日期範圍篩選 ─────────────────────────────────────────────────────────────

def filter_date_range(
    df: pd.DataFrame,
    start_date,
    end_date,
) -> pd.DataFrame:
    """篩選 trade_date 在 [start_date, end_date] 區間內的列。"""
    if df.empty:
        return df

    start = pd.Timestamp(start_date)
    end   = pd.Timestamp(end_date)
    mask  = (df["trade_date"] >= start) & (df["trade_date"] <= end)
    return df[mask].reset_index(drop=True)
