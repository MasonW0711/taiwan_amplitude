"""
fetcher.py — 資料抓取模組
  - fetch_stock_ohlc : 向 TWSE 逐月抓取股票日 OHLC
  - fetch_futures_ohlc: 向 TAIFEX POST 下載期貨日 OHLC CSV
"""

from __future__ import annotations

import io
import time
import warnings
from datetime import date, timedelta

import pandas as pd
import requests
import urllib3

# TWSE / TAIFEX 的 SSL 憑證缺少 Subject Key Identifier（伺服器端問題）。
# 本工具僅供本機使用，資料皆源自政府公開 API，以 verify=False 繞過驗證。
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
_SSL_VERIFY = False

from config import (
    COMMON_HEADERS,
    REQUEST_DELAY,
    REQUEST_TIMEOUT_LONG,
    REQUEST_TIMEOUT_SHORT,
    TAIFEX_PAGE_URL,
    TAIFEX_POST_URL,
    TWSE_BASE_URL,
)


# ─── 自訂例外 ─────────────────────────────────────────────────────────────────

class DataFetchError(Exception):
    """資料抓取失敗時拋出"""


# ─── 工具函式 ─────────────────────────────────────────────────────────────────

def _iter_months(start: date, end: date):
    """逐月產生 (first_day_of_month) 直到 end 所在月份。"""
    cur = start.replace(day=1)
    last = end.replace(day=1)
    while cur <= last:
        yield cur
        # 月份遞增
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)


# ─── 股票資料抓取 ─────────────────────────────────────────────────────────────

def fetch_stock_ohlc(symbol: str, start_date: date, end_date: date) -> pd.DataFrame:
    """
    向 TWSE 逐月抓取股票日 OHLC，合併後回傳原始 DataFrame。

    回傳欄位（TWSE 原始）：
        日期, 開盤價, 最高價, 最低價, 收盤價  （及其他）

    Raises:
        DataFetchError: 網路錯誤或 API 明確回傳失敗
    """
    all_frames: list[pd.DataFrame] = []

    for month_start in _iter_months(start_date, end_date):
        date_str = month_start.strftime("%Y%m%d")
        params = {
            "response": "json",
            "date":     date_str,
            "stockNo":  symbol,
        }

        try:
            resp = requests.get(
                TWSE_BASE_URL,
                params=params,
                headers=COMMON_HEADERS,
                timeout=REQUEST_TIMEOUT_SHORT,
                verify=_SSL_VERIFY,
            )
            resp.raise_for_status()
            payload = resp.json()
        except requests.exceptions.JSONDecodeError:
            raise DataFetchError("TWSE API 回傳非 JSON 格式，請稍後再試")
        except requests.RequestException as exc:
            raise DataFetchError(f"TWSE API 連線失敗：{exc}")

        stat = payload.get("stat", "")
        # "OK" => 有資料；其餘（查詢中、N/A）=> 本月無資料，跳過
        if stat != "OK":
            time.sleep(REQUEST_DELAY)
            continue

        fields = payload.get("fields", [])
        rows   = payload.get("data",   [])
        if not rows:
            time.sleep(REQUEST_DELAY)
            continue

        df = pd.DataFrame(rows, columns=fields)
        all_frames.append(df)
        time.sleep(REQUEST_DELAY)

    if not all_frames:
        return pd.DataFrame()

    return pd.concat(all_frames, ignore_index=True)


# ─── 期貨資料抓取 ─────────────────────────────────────────────────────────────

def fetch_futures_ohlc(product: str, start_date: date, end_date: date) -> pd.DataFrame:
    """
    向 TAIFEX POST 下載期貨日 OHLC CSV（含日盤與夜盤），回傳原始 DataFrame。

    回傳欄位（TAIFEX 原始，BIG5 解碼後）：
        交易日期, 契約, 到期月份(週別), 最高價, 最低價, 收盤價, 成交量, 交易時段  等

    Raises:
        DataFetchError: 網路錯誤或回傳無效內容
    """
    session = requests.Session()
    session.headers.update(COMMON_HEADERS)

    session.verify = _SSL_VERIFY

    # 先 GET 頁面，確保 cookie 初始化
    try:
        session.get(TAIFEX_PAGE_URL, timeout=REQUEST_TIMEOUT_SHORT)
    except requests.RequestException:
        pass  # cookie 初始化失敗不影響後續 POST

    #  commodity_id 在 TAIFEX API 中需補空白至 7 字元（系統欄位格式）
    commodity_id_padded = product.ljust(7)

    # TAIFEX 只有前一交易日以前的資料；若 end_date 為今日或未來，自動退回昨日
    max_end = date.today() - timedelta(days=1)
    if end_date > max_end:
        end_date = max_end

    # TAIFEX 每次查詢最多 29 個日曆天（含首尾）。將長期區間切成每段 ≤28 天。
    _CHUNK_DAYS = 28
    chunks: list[tuple[date, date]] = []
    chunk_start = start_date
    while chunk_start <= end_date:
        chunk_end = min(chunk_start + timedelta(days=_CHUNK_DAYS), end_date)
        chunks.append((chunk_start, chunk_end))
        chunk_start = chunk_end + timedelta(days=1)

    commodity_id_padded = product.ljust(7)
    all_frames: list[pd.DataFrame] = []

    for chunk_s, chunk_e in chunks:
        form_data = {
            "down_type":      "1",
            "commodity_id":   commodity_id_padded,
            "commodity_id2":  "",
            "queryStartDate": chunk_s.strftime("%Y/%m/%d"),
            "queryEndDate":   chunk_e.strftime("%Y/%m/%d"),
        }

        try:
            resp = session.post(
                TAIFEX_POST_URL,
                data=form_data,
                headers={"Referer": TAIFEX_PAGE_URL},
                timeout=REQUEST_TIMEOUT_LONG,
                verify=_SSL_VERIFY,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise DataFetchError(f"TAIFEX API 連線失敗：{exc}")

        # 解碼（TAIFEX CSV 使用 BIG5/cp950）
        raw_bytes = resp.content
        content: str | None = None
        for encoding in ("cp950", "big5", "utf-8-sig", "utf-8"):
            try:
                content = raw_bytes.decode(encoding)
                break
            except (UnicodeDecodeError, LookupError):
                continue

        if content is None:
            continue  # 該期間解碼失敗，跳過

        content = content.lstrip("\ufeff")
        snippet = content[:200].lower()
        if "<html" in snippet or "<!doctype" in snippet:
            continue  # 該期間無資料或錯誤，跳過

        if len(content.strip()) < 50:
            continue

        try:
            df_chunk = pd.read_csv(
                io.StringIO(content),
                thousands=",",
                index_col=False,
                on_bad_lines="skip",
            )
        except TypeError:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                df_chunk = pd.read_csv(  # type: ignore[call-arg]
                    io.StringIO(content),
                    thousands=",",
                    index_col=False,
                    error_bad_lines=False,
                )

        if not df_chunk.empty:
            all_frames.append(df_chunk)

        time.sleep(REQUEST_DELAY)

    if not all_frames:
        return pd.DataFrame()

    return pd.concat(all_frames, ignore_index=True)

