"""fetcher 模組測試：重試/退避、TWSE 限速辨識、TAIFEX 解碼與抓取（全程不連網）。"""

from __future__ import annotations

from datetime import date

import pytest
import requests

import fetcher
from fetcher import (
    DataFetchError,
    _client_error_status,
    _decode_taifex_bytes,
    _is_no_data_stat,
    _send_with_retry,
    fetch_futures_ohlc,
    fetch_stock_ohlc,
)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """避免重試/節流的真實 sleep 拖慢測試。"""
    monkeypatch.setattr(fetcher.time, "sleep", lambda *a, **k: None)


# ─── 測試替身 ──────────────────────────────────────────────────────────────────

class FakeResp:
    def __init__(self, *, json_data=None, status_code=200, content=b"", raise_exc=None):
        self._json = json_data
        self.status_code = status_code
        self.content = content
        self._raise_exc = raise_exc

    def raise_for_status(self):
        if self._raise_exc is not None:
            raise self._raise_exc

    def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json


def _http_error(status):
    return requests.exceptions.HTTPError(response=FakeResp(status_code=status))


# ─── 純函式 ─────────────────────────────────────────────────────────────────────

def test_is_no_data_stat():
    assert _is_no_data_stat("很抱歉，沒有符合條件的資料!")
    assert not _is_no_data_stat("系統忙碌中，請稍後再試")


def test_client_error_status_4xx_except_429():
    assert _client_error_status(_http_error(404)) == 404
    assert _client_error_status(_http_error(429)) is None  # 429 應重試
    assert _client_error_status(_http_error(503)) is None  # 5xx 應重試


# ─── _send_with_retry ──────────────────────────────────────────────────────────

def test_send_with_retry_4xx_no_retry():
    calls = {"n": 0}

    def send():
        calls["n"] += 1
        return FakeResp(raise_exc=_http_error(404))

    with pytest.raises(DataFetchError):
        _send_with_retry(send, "X")
    assert calls["n"] == 1  # 4xx 不重試


def test_send_with_retry_5xx_then_success():
    calls = {"n": 0}

    def send():
        calls["n"] += 1
        if calls["n"] < 2:
            return FakeResp(raise_exc=_http_error(503))
        return FakeResp(json_data={"ok": True})

    resp = _send_with_retry(send, "X")
    assert resp.json() == {"ok": True}
    assert calls["n"] == 2


def test_send_with_retry_exhausts_and_raises():
    def send():
        raise requests.exceptions.ConnectionError("boom")

    with pytest.raises(DataFetchError):
        _send_with_retry(send, "X")


# ─── _decode_taifex_bytes ──────────────────────────────────────────────────────

def test_decode_taifex_bytes_cp950():
    text = "交易日期,最高價\n2024/03/01,100"
    assert _decode_taifex_bytes(text.encode("cp950")) == text


def test_decode_taifex_bytes_unknown_returns_none():
    # 構造在所有候選編碼下皆無法解碼的 bytes（孤立的 UTF-8 續位元組）
    assert _decode_taifex_bytes(b"\xff\xfe\xfa\x80\x81") is None


# ─── fetch_stock_ohlc ──────────────────────────────────────────────────────────

def _patch_twse(monkeypatch, responses):
    """responses: 依序回傳的 FakeResp 或可呼叫物（拋例外用）。"""
    seq = iter(responses)

    def fake_get(*args, **kwargs):
        item = next(seq)
        if callable(item):
            return item()
        return item

    monkeypatch.setattr(fetcher.requests, "get", fake_get)


def test_fetch_stock_no_data_stat_returns_empty(monkeypatch):
    _patch_twse(
        monkeypatch,
        [FakeResp(json_data={"stat": "很抱歉，沒有符合條件的資料!"})],
    )
    out = fetch_stock_ohlc("2330", date(2024, 3, 1), date(2024, 3, 1))
    assert out.empty


def test_fetch_stock_busy_stat_raises(monkeypatch):
    _patch_twse(
        monkeypatch,
        [FakeResp(json_data={"stat": "系統忙碌中，請稍後再試"})],
    )
    with pytest.raises(DataFetchError):
        fetch_stock_ohlc("2330", date(2024, 3, 1), date(2024, 3, 1))


def test_fetch_stock_ok_returns_dataframe(monkeypatch):
    payload = {
        "stat": "OK",
        "fields": ["日期", "最高價", "最低價", "收盤價"],
        "data": [["113/03/01", "110.0", "100.0", "105.0"]],
    }
    _patch_twse(monkeypatch, [FakeResp(json_data=payload)])
    out = fetch_stock_ohlc("2330", date(2024, 3, 1), date(2024, 3, 1))
    assert list(out.columns) == ["日期", "最高價", "最低價", "收盤價"]
    assert len(out) == 1


def test_fetch_stock_retries_then_succeeds(monkeypatch):
    payload = {"stat": "OK", "fields": ["日期"], "data": [["113/03/01"]]}

    def boom():
        raise requests.exceptions.ConnectionError("transient")

    _patch_twse(monkeypatch, [boom, FakeResp(json_data=payload)])
    out = fetch_stock_ohlc("2330", date(2024, 3, 1), date(2024, 3, 1))
    assert len(out) == 1


# ─── fetch_futures_ohlc ────────────────────────────────────────────────────────

class FakeSession:
    def __init__(self, post_content: bytes):
        self.headers = {}
        self.verify = None
        self._post_content = post_content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, *args, **kwargs):
        return FakeResp(content=b"")

    def post(self, *args, **kwargs):
        return FakeResp(content=self._post_content)


def test_fetch_futures_returns_dataframe(monkeypatch):
    csv = (
        "交易日期,到期月份(週別),最高價,最低價,收盤價,成交量,交易時段\n"
        "2024/03/01,202403,19100,18900,19050,120000,一般\n"
        "2024/03/01,202404,19080,18950,19000,5000,一般\n"
    )
    monkeypatch.setattr(
        fetcher.requests, "Session", lambda: FakeSession(csv.encode("cp950"))
    )
    out = fetch_futures_ohlc("TX", date(2024, 3, 1), date(2024, 3, 5))
    assert "交易日期" in out.columns
    assert len(out) == 2


def test_fetch_futures_empty_when_no_chunks(monkeypatch):
    # end_date 早於 start_date → 無 chunk，直接回空（且不應呼叫網路）
    def boom():
        raise AssertionError("不應建立 Session")

    monkeypatch.setattr(fetcher.requests, "Session", boom)
    out = fetch_futures_ohlc("TX", date(2024, 3, 10), date(2024, 3, 1))
    assert out.empty
