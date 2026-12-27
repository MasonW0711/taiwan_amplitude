import gzip
import json
import sqlite3
from contextlib import closing
from datetime import date

import pytest
import requests

import tx_store as tx
from calculator import compute_amplitude
from fetcher import DataFetchError

FRIDAY = date(2026, 12, 18)
MONDAY = date(2026, 12, 21)


def daily(session="一般", **fields):
    row = {
        "Contract": "TX",
        "Date": "20261221",
        "TradingSession": session,
        "ContractMonth(Week)": "202701",
        "Open": "100",
        "High": "112",
        "Low": "98",
        "Last": "109",
        "Volume": "200",
    }
    return {**row, **fields}


def history(*lines):
    return gzip.compress(
        ("datetime,contract,open,high,low,close,volume\n" + "\n".join(lines)).encode()
    )


@pytest.fixture
def sources(tmp_path, monkeypatch):
    monkeypatch.setattr(tx, "SNAPSHOT", tmp_path / "quotes.csv")
    monkeypatch.setenv("TAIWAN_TX_DB", str(tmp_path / "tx.db"))
    responses = {
        tx.OFFICIAL: json.dumps([daily(), daily("盤後", High="120", Low="90")]),
        tx.HISTORY.format("day"): history(
            "2026-12-18,202701,80,90,70,85,10", "2026-12-21,202701,90,95,80,91,20"
        ),
        tx.HISTORY.format("night"): history(
            "2026-12-18,202701,80,200,50,90,12", "2026-12-21,202701,80,90,70,81,21"
        ),
    }

    def download(url):
        if url not in responses:
            raise requests.Timeout()
        return responses[url]

    monkeypatch.setattr(tx, "_download", download)
    return responses


def test_select_liquid_outright_contract(sources):
    sources[tx.OFFICIAL] = json.dumps(
        [
            daily(Contract="MTX", Volume="900"),
            daily(Volume="400", **{"ContractMonth(Week)": "202701/202702"}),
            daily(Volume="20", High="140"),
            daily(),
            daily("盤後", Last="-"),
        ]
    )
    assert tx._official() == [("2026-12-21", "日盤", "202701", 100, 112, 98, 109, 200)]


def test_official_priority_same_trade_date_and_day_close(sources):
    assert tx.sync_tx() == []
    for session, amplitude in [("連續盤", 30), ("夜盤", 30), ("日盤", 14)]:
        df, warnings = tx.read_tx(FRIDAY, MONDAY, session)
        assert not warnings and len(df) == 2
        assert compute_amplitude(df).iloc[-1].amplitude == amplitude
        assert df.iloc[-1].close == 109
    assert tx.read_tx(MONDAY, MONDAY, "連續盤")[0].iloc[0].low == 90


def test_backfill_idempotent_and_official_corrections(sources):
    tx.sync_tx()
    with closing(sqlite3.connect(tx.database_path())) as db, db:
        db.execute("DELETE FROM tx_bars WHERE trade_date='2026-12-18'")
    sources[tx.OFFICIAL] = json.dumps([daily(High="117")])
    tx.sync_tx()
    tx.sync_tx()
    days, _ = tx.read_tx(FRIDAY, MONDAY, "日盤")
    assert days.high.tolist() == [90, 117]
    nights, _ = tx.read_tx(FRIDAY, MONDAY, "夜盤")
    assert nights.high.tolist() == [200, 120]


def test_offline_fallback_and_empty_cache(sources):
    sources.clear()
    assert len(tx.sync_tx()) == 3
    with pytest.raises(DataFetchError):
        tx.read_tx(FRIDAY, MONDAY, "日盤")
    sources[tx.OFFICIAL] = json.dumps([daily()])
    assert len(tx.sync_tx()) == 2
    sources.clear()
    assert len(tx.sync_tx()) == 3
    df, warnings = tx.read_tx(MONDAY, MONDAY, "日盤")
    assert len(df) == 1 and warnings
    with pytest.raises(DataFetchError):
        tx.read_tx(MONDAY, MONDAY, "連續盤")


def test_bad_sources_do_not_replace_or_partially_write(sources):
    tx.sync_tx()
    sources[tx.OFFICIAL] = "<html>not a report</html>"
    sources[tx.HISTORY.format("night")] = b"bad gzip"
    sources[tx.HISTORY.format("day")] = history(
        "2026-12-18,202701,80,99,70,85,10", "2026-12-21,202701,90,95,80,999,20"
    )
    assert len(tx.sync_tx()) == 3
    assert tx.read_tx(FRIDAY, MONDAY, "日盤")[0].high.tolist() == [90, 112]


def test_daily_schedule_and_retry():
    from datetime import datetime

    before = datetime(2026, 12, 24, 16, 15, tzinfo=tx.TAIPEI)
    after = datetime(2026, 12, 24, 17, 30, tzinfo=tx.TAIPEI)
    assert tx.next_delay(before, False) == 900
    assert tx.next_delay(before, True) == 900
    assert tx.next_delay(after, False) == 23 * 3600
    assert tx.next_delay(after, True) == 3600


def test_snapshot_restores_in_clean_offline_environment(sources, tmp_path, monkeypatch):
    assert not tx.sync_tx()
    tx.export_snapshot()
    original = tx.SNAPSHOT.read_bytes()
    monkeypatch.setenv("TAIWAN_TX_DB", str(tmp_path / "fresh.sqlite3"))
    sources.clear()
    assert len(tx.sync_tx()) == 3
    df, warnings = tx.read_tx(FRIDAY, MONDAY, "連續盤")
    assert not warnings
    assert df.high.tolist() == [200, 120]
    tx.export_snapshot()
    assert tx.SNAPSHOT.read_bytes() == original


def test_incomplete_latest_session_does_not_replace_snapshot(sources):
    tx.sync_tx()
    tx.export_snapshot()
    original = tx.SNAPSHOT.read_bytes()
    sources[tx.OFFICIAL] = json.dumps([daily(Date="20261222")])
    tx.sync_tx()
    with pytest.raises(ValueError, match="缺少"):
        tx.export_snapshot()
    assert tx.SNAPSHOT.read_bytes() == original
