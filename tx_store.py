"""台指期日報。官方和歷史檔的夜盤日期都已是所屬交易日。"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
import os
import sqlite3
import zlib
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from cleaner import UNIFIED_COLS
from config import REQUEST_TIMEOUT_LONG
from fetcher import DataFetchError

OFFICIAL = "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"
HISTORY = (
    "https://raw.githubusercontent.com/xswcde12345-byte/tw-kline-data/"
    "main/data/free/TX_FinMind/TX_{}_1d.csv.gz"
)
TAIPEI = timezone(timedelta(hours=8))
DEFAULT_DB = Path(__file__).with_name("data") / "tx.sqlite3"


def _download(url):
    with requests.get(url, timeout=REQUEST_TIMEOUT_LONG, stream=True) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > 5_000_000:
                raise ValueError("行情檔超過大小限制")
        return data


def _bar(day, session, month, opening, high, low, close, volume):
    prices = tuple(map(float, (opening, high, low, close)))
    op, hi, lo, last = prices
    qty = int(volume)
    if not (
        len(month) == 6
        and month.isdecimal()
        and 1 <= int(month[4:]) <= 12
        and all(map(math.isfinite, prices))
        and 0 < lo <= last <= hi
        and lo <= op <= hi
        and qty > 0
    ):
        raise ValueError(f"{day} {session} 行情不合理")
    return (day.isoformat(), session, month, *prices, qty)


def _history(period, session):
    with gzip.GzipFile(fileobj=io.BytesIO(_download(HISTORY.format(period)))) as f:
        content = f.read(4_000_001)
    if len(content) > 4_000_000:
        raise ValueError("解壓後的行情檔超過大小限制")
    bars = {}
    for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
        day = date.fromisoformat(row["datetime"])
        if day in bars:
            raise ValueError("歷史行情日期重複")
        bars[day] = _bar(
            day,
            session,
            row["contract"],
            row["open"],
            row["high"],
            row["low"],
            row["close"],
            row["volume"],
        )
    return list(bars.values())


def _official():
    # 排除跨月價差，逐交易日、時段選成交量最大的單式契約。
    best = {}
    for row in json.loads(_download(OFFICIAL)):
        if row["Contract"].strip() != "TX":
            continue
        month = row["ContractMonth(Week)"].strip()
        if not month.isdecimal() or any(
            row[k] in ("", "-", "--") for k in ("Open", "High", "Low", "Last", "Volume")
        ):
            continue
        if int(row["Volume"]) == 0:
            continue
        day = datetime.strptime(row["Date"], "%Y%m%d").date()
        session = {"一般": "日盤", "盤後": "夜盤"}[row["TradingSession"].strip()]
        bar = _bar(
            day,
            session,
            month,
            row["Open"],
            row["High"],
            row["Low"],
            row["Last"],
            row["Volume"],
        )
        key = day, session
        if key not in best or bar[-1] > best[key][-1]:
            best[key] = bar
    return list(best.values())


def database_path():
    return Path(os.getenv("TAIWAN_TX_DB", str(DEFAULT_DB))).expanduser()


SNAPSHOT = DEFAULT_DB.with_name("tx_daily.csv")
FIELDS = [
    "trade_date",
    "session",
    "contract",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "source",
]


def _restore_snapshot(db):
    if not SNAPSHOT.exists():
        return
    with SNAPSHOT.open(encoding="utf-8", newline="") as f, db:
        reader = csv.DictReader(f)
        if reader.fieldnames != FIELDS:
            raise ValueError("台指期快照欄位不符")
        for row in reader:
            session, source = row["session"], row["source"]
            if session not in ("日盤", "夜盤") or source not in (
                "TAIFEX",
                "歷史" + session,
            ):
                raise ValueError("台指期快照的來源或交易時段不符")
            bar = _bar(
                date.fromisoformat(row["trade_date"]),
                session,
                row["contract"],
                row["open"],
                row["high"],
                row["low"],
                row["close"],
                row["volume"],
            )
            db.execute(
                """INSERT INTO tx_bars VALUES (?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(trade_date, session) DO UPDATE SET
                         contract=excluded.contract, open=excluded.open, high=excluded.high,
                         low=excluded.low, close=excluded.close, volume=excluded.volume,
                         source=excluded.source
                       WHERE source != 'TAIFEX' AND excluded.source = 'TAIFEX'""",
                bar + (source,),
            )


def export_snapshot():
    """按最新交易日保留 120 個日曆日。休市時不因日期變動產生提交。"""
    with closing(sqlite3.connect(database_path())) as db:
        rows = db.execute("""SELECT * FROM tx_bars
            WHERE trade_date >= (SELECT date(max(trade_date), '-119 days') FROM tx_bars)
            ORDER BY trade_date, session""").fetchall()
    if not rows or len(rows) < 2 or rows[-1][0] != rows[-2][0]:
        raise ValueError("最新交易日缺少日盤或夜盤，保留原快照")
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    temp = SNAPSHOT.with_suffix(".csv.tmp")
    with temp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(FIELDS)
        writer.writerows(rows)
    temp.replace(SNAPSHOT)
    print(f"台指期快照 {rows[0][0]} 至 {rows[-1][0]}，共 {len(rows)} 筆")


def sync_tx():
    """每個來源分開驗證和提交。重新比對全檔可補中段缺口，官方記錄優先。"""
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    warnings = []
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS tx_bars (
            trade_date TEXT NOT NULL, session TEXT NOT NULL, contract TEXT NOT NULL,
            open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
            volume INTEGER NOT NULL, source TEXT NOT NULL, PRIMARY KEY(trade_date, session))""")
        _restore_snapshot(db)
        for name, load in [
            ("TAIFEX", _official),
            ("歷史日盤", lambda: _history("day", "日盤")),
            ("歷史夜盤", lambda: _history("night", "夜盤")),
        ]:
            try:
                rows = load()
                if not rows:
                    raise ValueError("沒有有效行情")
            except (
                OSError,
                EOFError,
                csv.Error,
                zlib.error,
                OverflowError,
                KeyError,
                ValueError,
                TypeError,
                AttributeError,
            ) as exc:
                warnings.append(
                    f"{name} 更新失敗（{type(exc).__name__}），僅使用其餘可用資料。"
                )
                continue
            with db:
                db.executemany(
                    """
                    INSERT INTO tx_bars VALUES (?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(trade_date, session) DO UPDATE SET
                        contract=excluded.contract, open=excluded.open, high=excluded.high,
                        low=excluded.low, close=excluded.close, volume=excluded.volume,
                        source=excluded.source
                    WHERE (source != 'TAIFEX' OR excluded.source = 'TAIFEX')
                      AND (contract,open,high,low,close,volume,source) !=
                          (excluded.contract,excluded.open,excluded.high,excluded.low,
                           excluded.close,excluded.volume,excluded.source)
                """,
                    (bar + (name,) for bar in rows),
                )
    return warnings


def read_tx(start: date, end: date, session: str):
    """連續盤只合併相同交易日的兩盤，避免將缺漏誤當完整行情。"""
    with closing(sqlite3.connect(database_path(), timeout=15)) as db:
        df = pd.read_sql_query(
            """
            SELECT trade_date, 'TX' AS symbol, session, high, low, close
            FROM tx_bars WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date, session
        """,
            db,
            params=(start.isoformat(), end.isoformat()),
            parse_dates=["trade_date"],
        )
    if df.empty:
        raise DataFetchError("所選期間沒有可用的台指期行情，請檢查資料來源與日期。")
    days = df[df.session == "日盤"].set_index("trade_date")
    nights = df[df.session == "夜盤"].set_index("trade_date")
    missing = days.index.symmetric_difference(nights.index)
    warnings = []
    if len(missing):
        warnings.append(f"{len(missing)} 個交易日僅有單一時段，連續盤已排除這些日期。")
    if session == "連續盤":
        both = days.index.intersection(nights.index)
        result = days.loc[both].copy()
        result["session"] = session
        result["high"] = pd.concat([result.high, nights.loc[both].high], axis=1).max(
            axis=1
        )
        result["low"] = pd.concat([result.low, nights.loc[both].low], axis=1).min(
            axis=1
        )
    else:
        result = {"日盤": days, "夜盤": nights}[session]
    if result.empty:
        raise DataFetchError(f"所選期間缺少完整台指期{session}行情。")
    return result.reset_index()[UNIFIED_COLS], warnings


def next_delay(now: datetime, failed: bool) -> float:
    target = now.replace(hour=16, minute=30, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    delay = (target - now).total_seconds()
    return min(delay, 3600) if failed else delay


if __name__ == "__main__":
    import argparse
    import time

    parser = argparse.ArgumentParser(description="同步台指期 SQLite")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--snapshot", action="store_true", help="匯出 GitHub Actions 行情快照"
    )
    modes.add_argument(
        "--watch", action="store_true", help="持續執行，每天台北時間 16:30 同步"
    )
    args = parser.parse_args()
    while True:
        messages = sync_tx()
        now = datetime.now(TAIPEI)
        print(now.isoformat(), database_path(), messages or "同步完成", flush=True)
        if args.snapshot and not messages:
            export_snapshot()
        if not args.watch:
            raise SystemExit(int(bool(messages)))
        time.sleep(next_delay(now, bool(messages)))
