"""
config.py — 集中管理所有預設參數與設定
"""

# ─── 預設查詢設定 ─────────────────────────────────────────────────────────────

DEFAULT_STOCK: str = "2330"          # 預設股票代號（台積電）
DEFAULT_FUTURES_PRODUCT: str = "TX"  # 預設期貨商品（台指期）
DEFAULT_SESSION: str = "日盤"         # 預設交易時段
DEFAULT_PERIOD_DAYS: int = 90        # 預設查詢天數

# 連續盤需「前一交易日夜盤」，故多抓這幾天前置資料，待夜盤推移後再裁回查詢區間，
# 避免查詢首日缺前夜盤而振幅低估。需足以跨越農曆春節等長假（最長約 9~10 天）。
FUTURES_CONTINUOUS_LOOKBACK_DAYS: int = 14

# 抓取結果快取秒數（TWSE/TAIFEX 日資料一日更新一次，半小時足以避免重複抓取）
CACHE_TTL_SECONDS: int = 1800

# ─── 資料類型 ─────────────────────────────────────────────────────────────────

DATA_TYPES = ["股票", "期貨"]

# ─── 期貨商品清單 ─────────────────────────────────────────────────────────────

FUTURES_PRODUCTS: dict[str, str] = {
    "TX":  "台指期",
    "MTX": "小台期",
    "TE":  "電子期",
    "TF":  "金融期",
}

FUTURES_SESSIONS = ["日盤", "連續盤"]

# ─── TAIFEX 交易時段代號 ──────────────────────────────────────────────────────

TAIFEX_DAY_SESSION   = "一般"   # 日盤
TAIFEX_NIGHT_SESSION = "盤後"   # 夜盤（TAIFEX 用語：盤後）

# ─── API 端點 ─────────────────────────────────────────────────────────────────

TWSE_BASE_URL   = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
TAIFEX_PAGE_URL = "https://www.taifex.com.tw/cht/3/dlFutDailyMarketView"
TAIFEX_POST_URL = "https://www.taifex.com.tw/cht/3/futDataDown"

# ─── HTTP Headers ────────────────────────────────────────────────────────────

COMMON_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# ─── 請求間隔（秒），避免被 TWSE 限速 ────────────────────────────────────────

REQUEST_DELAY: float = 0.35

# ─── 請求逾時設定（秒）────────────────────────────────────────────────────────

REQUEST_TIMEOUT_SHORT: int = 15
REQUEST_TIMEOUT_LONG:  int = 30

# ─── 重試設定（暫時性錯誤：連線失敗 / 5xx / 429）──────────────────────────────

REQUEST_MAX_RETRIES:   int   = 3      # 含首次共嘗試次數
REQUEST_RETRY_BACKOFF: float = 0.8    # 指數退避基數（秒）：0.8、1.6、3.2…

# ─── SSL 驗證 ─────────────────────────────────────────────────────────────────
# TWSE / TAIFEX 伺服器憑證缺少 Subject Key Identifier，部分環境會驗證失敗。
# 預設關閉驗證以利本機使用；若你的環境憑證鏈正常，請改為 True 以恢復 MITM 防護，
# 或指定憑證 bundle 路徑（字串）交由 requests 驗證。
SSL_VERIFY: bool | str = False
