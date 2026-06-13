"""
fetcher.py — 資料抓取模組
  - fetch_stock_ohlc : 向 TWSE 逐月抓取股票日 OHLC
  - fetch_futures_ohlc: 向 TAIFEX POST 下載期貨日 OHLC CSV

本模組為純資料抓取層，不依賴 Streamlit；快取由上層（app.py）以
st.cache_data 包裝，方便單元測試直接呼叫本模組函式。
"""

from __future__ import annotations

import io
import time
from datetime import date, timedelta

import pandas as pd
import requests
import urllib3

from config import (
    COMMON_HEADERS,
    REQUEST_DELAY,
    REQUEST_MAX_RETRIES,
    REQUEST_RETRY_BACKOFF,
    REQUEST_TIMEOUT_LONG,
    REQUEST_TIMEOUT_SHORT,
    SSL_VERIFY,
    TAIFEX_PAGE_URL,
    TAIFEX_POST_URL,
    TWSE_BASE_URL,
)

# 關閉驗證時 urllib3 會對每次請求發出 InsecureRequestWarning，僅在此情況下抑制。
if SSL_VERIFY is False:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# ─── 自訂例外 ─────────────────────────────────────────────────────────────────

class DataFetchError(Exception):
    """資料抓取失敗時拋出"""


# ─── HTTP 重試 ────────────────────────────────────────────────────────────────

def _client_error_status(exc: requests.RequestException) -> int | None:
    """若為 4xx（429 除外）回傳狀態碼——這類錯誤重試無益，應直接放棄。"""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None and 400 <= status < 500 and status != 429:
        return status
    return None


def _send_with_retry(send, what: str) -> requests.Response:
    """
    送出 HTTP 請求（透過 send() callable），遇暫時性錯誤（連線失敗 / 5xx / 429）
    時以指數退避重試；4xx（429 除外）視為請求本身問題不重試。最終失敗拋 DataFetchError。
    """
    last_exc: Exception | None = None
    for attempt in range(REQUEST_MAX_RETRIES):
        try:
            resp = send()
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            status = _client_error_status(exc)
            if status is not None:
                raise DataFetchError(f"{what} 請求遭拒（HTTP {status}）") from exc
            if attempt < REQUEST_MAX_RETRIES - 1:
                time.sleep(REQUEST_RETRY_BACKOFF * (2 ** attempt))
    raise DataFetchError(
        f"{what} 連線失敗（已重試 {REQUEST_MAX_RETRIES} 次）：{last_exc}"
    )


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

# TWSE 「查無資料」回應的關鍵字；其餘非 OK 訊息（過載、限速、異常）一律視為錯誤，
# 以免把「被限速」誤判成「該月無交易」而靜默漏掉整個月。
_TWSE_NO_DATA_KEYWORDS = ("沒有", "查無", "無符合", "無資料")


def _is_no_data_stat(stat: str) -> bool:
    return any(k in stat for k in _TWSE_NO_DATA_KEYWORDS)


def _fetch_twse_month(symbol: str, date_str: str) -> dict:
    """抓取單月 TWSE 資料並回傳 payload dict，含重試（連線錯誤 / 過載回傳非 JSON）。"""
    params = {"response": "json", "date": date_str, "stockNo": symbol}
    last_exc: Exception | None = None
    for attempt in range(REQUEST_MAX_RETRIES):
        try:
            resp = requests.get(
                TWSE_BASE_URL,
                params=params,
                headers=COMMON_HEADERS,
                timeout=REQUEST_TIMEOUT_SHORT,
                verify=SSL_VERIFY,
            )
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.JSONDecodeError as exc:
            # 過載時 TWSE 可能回 200 + HTML，視為暫時性錯誤重試
            last_exc = exc
        except requests.RequestException as exc:
            last_exc = exc
            status = _client_error_status(exc)
            if status is not None:
                raise DataFetchError(f"TWSE API 請求遭拒（HTTP {status}）") from exc
        if attempt < REQUEST_MAX_RETRIES - 1:
            time.sleep(REQUEST_RETRY_BACKOFF * (2 ** attempt))
    raise DataFetchError(
        f"TWSE API 連線失敗（已重試 {REQUEST_MAX_RETRIES} 次）：{last_exc}"
    )


def fetch_stock_ohlc(symbol: str, start_date: date, end_date: date) -> pd.DataFrame:
    """
    向 TWSE 逐月抓取股票日 OHLC，合併後回傳原始 DataFrame。

    回傳欄位（TWSE 原始）：
        日期, 開盤價, 最高價, 最低價, 收盤價  （及其他）

    Raises:
        DataFetchError: 網路錯誤、API 過載/限速，或回傳非預期狀態
    """
    all_frames: list[pd.DataFrame] = []

    for month_start in _iter_months(start_date, end_date):
        date_str = month_start.strftime("%Y%m%d")
        payload  = _fetch_twse_month(symbol, date_str)

        stat = payload.get("stat", "")
        if stat != "OK":
            if _is_no_data_stat(stat):
                time.sleep(REQUEST_DELAY)
                continue  # 該月確實無資料，跳過
            # 過載 / 限速 / 其他異常：明確報錯，避免靜默漏資料
            raise DataFetchError(
                f"TWSE 回應異常（{stat or '空回應'}），可能為查詢過於頻繁，請稍後再試"
            )

        fields = payload.get("fields", [])
        rows   = payload.get("data",   [])
        if not rows:
            time.sleep(REQUEST_DELAY)
            continue

        all_frames.append(pd.DataFrame(rows, columns=fields))
        time.sleep(REQUEST_DELAY)

    if not all_frames:
        return pd.DataFrame()

    return pd.concat(all_frames, ignore_index=True)


# ─── 期貨資料抓取 ─────────────────────────────────────────────────────────────

# TAIFEX 每次查詢最多 29 個日曆天（含首尾）；切段時每段起點 +28 天 = 29 天。
_TAIFEX_CHUNK_DAYS = 28


def _decode_taifex_bytes(raw_bytes: bytes) -> str | None:
    """嘗試以 TAIFEX 可能使用的編碼解碼 CSV bytes；全部失敗回傳 None。"""
    for encoding in ("cp950", "big5", "utf-8-sig", "utf-8"):
        try:
            return raw_bytes.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def fetch_futures_ohlc(product: str, start_date: date, end_date: date) -> pd.DataFrame:
    """
    向 TAIFEX POST 下載期貨日 OHLC CSV（含日盤與夜盤），回傳原始 DataFrame。

    回傳欄位（TAIFEX 原始，BIG5 解碼後）：
        交易日期, 契約, 到期月份(週別), 最高價, 最低價, 收盤價, 成交量, 交易時段  等

    Raises:
        DataFetchError: 網路錯誤或回傳無效內容
    """
    # TAIFEX 只有前一交易日以前的資料；若 end_date 為今日或未來，自動退回昨日
    max_end = date.today() - timedelta(days=1)
    if end_date > max_end:
        end_date = max_end

    # 將長期區間切成每段 ≤29 天
    chunks: list[tuple[date, date]] = []
    chunk_start = start_date
    while chunk_start <= end_date:
        chunk_end = min(chunk_start + timedelta(days=_TAIFEX_CHUNK_DAYS), end_date)
        chunks.append((chunk_start, chunk_end))
        chunk_start = chunk_end + timedelta(days=1)

    if not chunks:
        return pd.DataFrame()

    # commodity_id 在 TAIFEX API 中需補空白至 7 字元（系統欄位格式）
    commodity_id_padded = product.ljust(7)
    all_frames: list[pd.DataFrame] = []

    with requests.Session() as session:
        session.headers.update(COMMON_HEADERS)
        session.verify = SSL_VERIFY

        # 先 GET 頁面，確保 cookie 初始化（失敗不影響後續 POST）
        try:
            session.get(TAIFEX_PAGE_URL, timeout=REQUEST_TIMEOUT_SHORT)
        except requests.RequestException:
            pass

        for chunk_s, chunk_e in chunks:
            form_data = {
                "down_type":      "1",
                "commodity_id":   commodity_id_padded,
                "commodity_id2":  "",
                "queryStartDate": chunk_s.strftime("%Y/%m/%d"),
                "queryEndDate":   chunk_e.strftime("%Y/%m/%d"),
            }

            resp = _send_with_retry(
                lambda fd=form_data: session.post(
                    TAIFEX_POST_URL,
                    data=fd,
                    headers={"Referer": TAIFEX_PAGE_URL},
                    timeout=REQUEST_TIMEOUT_LONG,
                ),
                "TAIFEX API",
            )

            content = _decode_taifex_bytes(resp.content)
            if content is None:
                continue  # 該期間解碼失敗，跳過

            content = content.lstrip("\ufeff")
            snippet = content[:200].lower()
            if "<html" in snippet or "<!doctype" in snippet:
                continue  # 該期間無資料或錯誤頁，跳過
            if len(content.strip()) < 50:
                continue

            try:
                df_chunk = pd.read_csv(
                    io.StringIO(content),
                    thousands=",",
                    index_col=False,
                    on_bad_lines="skip",
                )
            except (pd.errors.ParserError, pd.errors.EmptyDataError):
                continue  # 該期間格式異常，跳過

            if not df_chunk.empty:
                all_frames.append(df_chunk)

            time.sleep(REQUEST_DELAY)

    if not all_frames:
        return pd.DataFrame()

    return pd.concat(all_frames, ignore_index=True)
