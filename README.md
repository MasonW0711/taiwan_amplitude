# 台股與期貨振幅分析

在專案目錄用 Python 3.11 執行。安裝依賴後啟動 Streamlit。

```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

## 台指期 TX

首頁預設查詢台北時間最近 90 個日曆日，含今天。每日行情只涵蓋來源已公布的交易日，沒有即時報價。其他期貨沿用期交所 CSV 查詢。

- [期交所每日行情](https://openapi.taifex.com.tw/v1/DailyMarketReportFut)提供最新資料。排除價差契約後，各時段選成交量最大的 TX 契約。
- [tw-kline-data](https://github.com/xswcde12345-byte/tw-kline-data) 提供第三方整理的 FinMind 日盤與夜盤歷史檔。下載位置為 `data/free/TX_FinMind/TX_{day,night}_1d.csv.gz`，需要連線至 `raw.githubusercontent.com`。歷史檔每個時段已選定一個契約，換月時可能與官方選取方式有差異。
- SQLite 每個交易日、時段各保留一筆，記錄合約、開高低收、成交量和來源。每次同步比對兩份完整歷史檔，補回缺漏並更新異動。官方資料優先，鏡像不能覆蓋已存入的官方行情。同步失敗時保留可用資料並顯示警告。
- 夜盤日期已是所屬交易日。連續盤取同一交易日兩個時段的最高與最低價，收盤取日盤。缺少任一時段時，連續盤跳過該日並提示。兩盤都缺且來源未提供的日期無法自動識別或還原。跨月時兩盤可能屬不同合約。

## 自動更新與儲存

首次查詢 TX 自動建立 `data/tx.sqlite3`。如要使用持久化磁碟，將環境變數 `TAIWAN_TX_DB` 設為可寫的 SQLite 檔案絕對路徑。網頁和排程程序需共用此路徑。資料庫已由 Git 忽略。

查詢共用 30 分鐘同步快取。「重整」會立即重新抓取。顯示 TX 結果的 Streamlit 頁面保持連線時，每小時同步資料庫。畫面保留原查詢，按「查詢」可讀取最新結果。

無人開啟網頁時，可在常駐主機執行下列程序。啟動時同步一次，接著每天台北時間 16:30 更新，來源失敗時最晚一小時後重試。停止主機或程序會中斷排程，下次啟動會重新補齊。

```bash
python tx_store.py --watch
```

已有外部排程器時，可改用 `python tx_store.py` 單次同步。任何來源失敗會回傳非零狀態。執行測試用 `python -m pip install -r requirements-dev.txt` 和 `python -m pytest -q`。

## GitHub Actions 每日更新

`.github/workflows/tx-daily.yml` 由 GitHub 主機執行，每天台北時間 16:30（UTC 08:30）觸發，不依賴網頁或本機常駐程序。GitHub 排程可能延遲，亦可從 Actions 的 TX daily quotes 選擇 Run workflow 手動補跑。儲存庫需允許 Actions 寫入 main。

工作流程執行 `python tx_store.py --snapshot`，同步後將最新交易日往回 120 個日曆日的行情存成 `data/tx_daily.csv`。來源失敗或最新交易日缺少任一時段時，工作流程會重試，三次失敗會保留原快照。若行情沒有改變，便不建立新提交。

網頁使用包含最新快照的程式版本時，會先從 CSV 補入 SQLite，再同步線上行情。獨立部署的主機須同步 main 才會收到新版 CSV。使用 GitHub Actions 時無須另開 `--watch`。
