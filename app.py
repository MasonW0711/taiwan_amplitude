"""
app.py — Streamlit 主程式（介面顯示模組）

啟動方式：
    cd ~/taiwan_amplitude
    streamlit run app.py
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from calculator import compute_amplitude, get_session_data, summarize
from cleaner import filter_date_range, normalize_futures, normalize_stock
from config import (
    CACHE_TTL_SECONDS,
    DATA_TYPES,
    DEFAULT_FUTURES_PRODUCT,
    DEFAULT_PERIOD_DAYS,
    DEFAULT_SESSION,
    DEFAULT_STOCK,
    FUTURES_CONTINUOUS_LOOKBACK_DAYS,
    FUTURES_PRODUCTS,
    FUTURES_SESSIONS,
)
from tx_store import TAIPEI, read_tx, sync_tx
from fetcher import DataFetchError, fetch_futures_ohlc, fetch_stock_ohlc

logger = logging.getLogger(__name__)

# ─── 頁面設定 ─────────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="台股／台灣期貨 日振幅分析",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ─── Custom CSS（響應式 + 卡片樣式 + 表格橫滑）────────────────────────────────

st.markdown(
    """
<style>
/* ── 統計卡片樣式 ── */
div[data-testid="metric-container"] {
    background: linear-gradient(135deg, #1a1f35 0%, #1e2540 100%);
    border-radius: 12px;
    padding: 18px 22px;
    border: 1px solid #2d3660;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.35);
    margin-bottom: 8px;
}
div[data-testid="metric-container"] > label {
    font-size: 0.82rem !important;
    color: #8fa3c9 !important;
    font-weight: 500;
}
div[data-testid="metric-container"] [data-testid="metric-value"] {
    font-size: 1.6rem !important;
    font-weight: 700;
}
div[data-testid="metric-container"] [data-testid="metric-delta"] {
    font-size: 0.78rem !important;
}

/* ── 表格橫向捲動 ── */
div[data-testid="stDataFrame"] > div {
    overflow-x: auto;
}

/* ── 手機版：卡片縱向排列 ── */
@media (max-width: 768px) {
    div[data-testid="column"] {
        min-width: 100% !important;
        flex: 1 1 100% !important;
    }
    div[data-testid="metric-container"] {
        margin-bottom: 12px;
    }
    /* 讓 sidebar button 全寬 */
    .stButton > button {
        width: 100%;
    }
}

/* ── Sidebar 標題樣式 ── */
.sidebar-section-title {
    font-size: 0.75rem;
    font-weight: 600;
    color: #8fa3c9;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin: 12px 0 4px 0;
}

/* ── 分隔線 ── */
hr.sidebar-divider {
    border: none;
    border-top: 1px solid #2d3660;
    margin: 14px 0;
}

/* ── 下載按鈕 ── */
div[data-testid="stDownloadButton"] > button {
    background: #2563eb;
    color: white;
    border-radius: 8px;
    border: none;
    padding: 8px 20px;
    font-weight: 600;
}
div[data-testid="stDownloadButton"] > button:hover {
    background: #1d4ed8;
}
</style>
""",
    unsafe_allow_html=True,
)


# ─── 工具函式 ─────────────────────────────────────────────────────────────────

@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def _cached_fetch_stock(symbol: str, start_date: date, end_date: date) -> pd.DataFrame:
    """fetch_stock_ohlc 的快取包裝（純抓取層與 Streamlit 解耦，故快取置於此層）。"""
    return fetch_stock_ohlc(symbol, start_date, end_date)


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def _cached_fetch_futures(product: str, start_date: date, end_date: date) -> pd.DataFrame:
    """fetch_futures_ohlc 的快取包裝。"""
    return fetch_futures_ohlc(product, start_date, end_date)


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def _sync_tx():
    try:
        return sync_tx()
    except (OSError, sqlite3.Error) as exc:
        logger.exception("台指期資料庫同步失敗")
        raise DataFetchError("無法寫入台指期 SQLite，請檢查 TAIWAN_TX_DB 路徑與權限。") from exc


def run_query(
    data_type: str,
    symbol: str,
    product: str,
    session_type: str,
    start_date: date,
    end_date: date,
) -> tuple[pd.DataFrame | None, dict | None, str | None]:
    """
    執行完整查詢流程：抓取 → 清理 → 計算振幅。

    回傳:
        (result_df, summary_dict, error_message)
        error_message 為 None 代表成功
    """
    warnings = []
    try:
        if data_type == "股票":
            raw = _cached_fetch_stock(symbol.strip(), start_date, end_date)
            if raw.empty:
                return (
                    None,
                    None,
                    f"股票 **{symbol}** 在所選期間無交易資料，"
                    "請確認代號是否正確，或調整日期區間",
                )
            df = normalize_stock(raw, symbol.strip())
            df = filter_date_range(df, start_date, end_date)
            # 股票無時段概念，直接計算
            df = compute_amplitude(df)

        elif product == "TX":
            warnings = _sync_tx()
            try:
                df, gaps = read_tx(start_date, end_date, session_type)
            except DataFetchError as exc:
                raise DataFetchError(" ".join([str(exc), *warnings])) from exc
            warnings.extend(gaps)
            df = compute_amplitude(df)
        else:  # 其他期貨
            # 連續盤需「前一交易日夜盤」；多抓一段前置資料，待夜盤推移合併後再裁回
            # 查詢區間，避免查詢首日缺前夜盤而振幅低估。日盤不需前置資料。
            lookback = (
                timedelta(days=FUTURES_CONTINUOUS_LOOKBACK_DAYS)
                if session_type == "連續盤"
                else timedelta(0)
            )
            raw = _cached_fetch_futures(product, start_date - lookback, end_date)
            if raw.empty:
                return (
                    None,
                    None,
                    f"期貨 **{product}**（{FUTURES_PRODUCTS.get(product, '')}）"
                    " 在所選期間無資料，請確認商品代號或調整日期區間",
                )
            df_all = normalize_futures(raw, product)
            # 先做時段處理（連續盤夜盤推移可用到前置日），再裁切回查詢區間
            df     = get_session_data(df_all, session_type)
            df     = filter_date_range(df, start_date, end_date)
            df     = compute_amplitude(df)

        if df.empty:
            return None, None, "查無符合條件之資料，請嘗試調整日期區間或商品設定"

        stats = summarize(df)
        stats["warnings"] = warnings
        return df, stats, None

    except DataFetchError as exc:
        return None, None, str(exc)
    except ValueError as exc:
        return None, None, f"資料格式異常：{exc}"
    except Exception:  # 捕捉非預期錯誤：記錄完整堆疊，對使用者僅顯示通用訊息
        logger.exception(
            "run_query 發生未預期錯誤 (data_type=%s, symbol=%s, product=%s)",
            data_type, symbol, product,
        )
        return None, None, "系統發生未預期錯誤，請稍後再試或調整查詢條件"


def build_chart(df: pd.DataFrame, chart_type: str) -> go.Figure:
    """建立 Plotly 折線圖或長條圖顯示每日振幅。"""
    x   = df["trade_date"]
    y   = df["amplitude"]
    sym = df["symbol"].iloc[0] if not df.empty else ""
    ses = df["session"].iloc[0] if not df.empty else ""

    color_main = "#4ade80"   # 綠色系
    color_avg  = "#f59e0b"   # 橘黃色（平均線）

    if chart_type == "折線圖":
        trace = go.Scatter(
            x=x,
            y=y,
            mode="lines+markers",
            name="日振幅",
            line=dict(color=color_main, width=2),
            marker=dict(size=5, color=color_main),
            hovertemplate="%{x|%Y/%m/%d}<br>振幅：<b>%{y:.2f}</b><extra></extra>",
        )
    else:
        trace = go.Bar(
            x=x,
            y=y,
            name="日振幅",
            marker_color=color_main,
            marker_line_width=0,
            hovertemplate="%{x|%Y/%m/%d}<br>振幅：<b>%{y:.2f}</b><extra></extra>",
        )

    fig = go.Figure(trace)

    # 平均振幅水平虛線
    avg = float(y.mean())
    fig.add_hline(
        y=avg,
        line_dash="dash",
        line_color=color_avg,
        line_width=1.5,
        annotation_text=f" 平均 {avg:.2f}",
        annotation_position="bottom right",
        annotation_font_color=color_avg,
    )

    fig.update_layout(
        title=dict(
            text=f"<b>{sym}</b>　{ses}　日振幅走勢",
            font=dict(size=16, color="#e2e8f0"),
            x=0.02,
        ),
        xaxis_title="交易日期",
        yaxis_title="振幅（點 / 元）",
        hovermode="x unified",
        plot_bgcolor="#0f1118",
        paper_bgcolor="#0f1118",
        font=dict(color="#c8d3e8", size=13),
        xaxis=dict(
            gridcolor="#1e2740",
            showgrid=True,
            zeroline=False,
        ),
        yaxis=dict(
            gridcolor="#1e2740",
            showgrid=True,
            zeroline=False,
        ),
        margin=dict(l=50, r=30, t=65, b=50),
        legend=dict(orientation="h", y=1.08),
    )
    return fig


def format_display_df(df: pd.DataFrame) -> pd.DataFrame:
    """將結果 DataFrame 轉換為顯示用格式（中文欄位名稱）。"""
    out = df.copy()
    out["trade_date"] = out["trade_date"].dt.strftime("%Y/%m/%d")
    out = out.rename(
        columns={
            "trade_date": "日期",
            "symbol":     "商品代號",
            "session":    "交易時段",
            "high":       "最高價",
            "low":        "最低價",
            "close":      "收盤價",
            "amplitude":  "日振幅",
        }
    )
    return out[["日期", "商品代號", "交易時段", "最高價", "最低價", "收盤價", "日振幅"]]


# ─── Session State 初始化 ─────────────────────────────────────────────────────

if "result_df"  not in st.session_state:
    st.session_state["result_df"]  = None
if "summary"    not in st.session_state:
    st.session_state["summary"]    = None
if "error_msg"  not in st.session_state:
    st.session_state["error_msg"]  = None
if "auto_loaded" not in st.session_state:
    st.session_state["auto_loaded"] = False
if "query_meta" not in st.session_state:
    st.session_state["query_meta"] = {}

# ─── Sidebar ──────────────────────────────────────────────────────────────────

with st.sidebar:
    st.markdown("## 📊 振幅分析系統")
    st.markdown('<hr class="sidebar-divider">', unsafe_allow_html=True)

    # 資料類型
    st.markdown('<p class="sidebar-section-title">資料類型</p>', unsafe_allow_html=True)
    data_type = st.radio(
        "資料類型",
        DATA_TYPES,
        index=DATA_TYPES.index("期貨"),
        horizontal=True,
        label_visibility="collapsed",
    )

    st.markdown('<hr class="sidebar-divider">', unsafe_allow_html=True)
    st.markdown('<p class="sidebar-section-title">商品設定</p>', unsafe_allow_html=True)

    # 商品選擇
    if data_type == "股票":
        symbol = st.text_input(
            "股票代號",
            value=DEFAULT_STOCK,
            placeholder="例：2330、0050、00878",
            help="輸入 TWSE 上市股票或 ETF 代號",
        )
        product      = None
        session_type = "日盤"

    else:  # 期貨
        product_keys   = list(FUTURES_PRODUCTS.keys())
        product_labels = [f"{k} — {v}" for k, v in FUTURES_PRODUCTS.items()]
        default_idx    = product_keys.index(DEFAULT_FUTURES_PRODUCT)

        sel_idx = st.selectbox(
            "期貨商品",
            range(len(product_keys)),
            format_func=lambda i: product_labels[i],
            index=default_idx,
        )
        product = product_keys[sel_idx]
        symbol  = product

        session_type = st.radio(
            "交易時段",
            ["日盤", "夜盤", "連續盤"] if product == "TX" else FUTURES_SESSIONS,
            help=(
                "**日盤**：08:45～13:45\n\n"
                "**夜盤（台指期）**：依期交所所屬交易日顯示\n\n"
                "**連續盤**：前一交易日夜盤 + 當日日盤合併計算"
            ),
        )

    st.markdown('<hr class="sidebar-divider">', unsafe_allow_html=True)
    st.markdown('<p class="sidebar-section-title">日期區間</p>', unsafe_allow_html=True)

    today         = datetime.now(TAIPEI).date()
    default_start = today - timedelta(days=DEFAULT_PERIOD_DAYS - 1)

    start_date = st.date_input(
        "開始日期",
        value=default_start,
        max_value=today,
    )
    end_date = st.date_input(
        "結束日期",
        value=today,
        min_value=start_date,
        max_value=today,
    )

    st.markdown('<hr class="sidebar-divider">', unsafe_allow_html=True)

    col_q, col_r = st.columns(2)
    with col_q:
        query_btn = st.button("🔍 查詢", use_container_width=True, type="primary")
    with col_r:
        refresh_btn = st.button("🔄 重整", use_container_width=True)

    # 說明
    st.markdown(
        '<hr class="sidebar-divider">'
        '<p style="font-size:0.72rem;color:#5a6a8a;line-height:1.6;">'
        "股票資料來源：TWSE OpenAPI<br>"
        "台指期：TAIFEX OpenAPI、FinMind 歷史鏡像<br>"
        "其他期貨：TAIFEX 公開資料<br>"
        "振幅 = 當日最高價 − 最低價"
        "</p>",
        unsafe_allow_html=True,
    )

# ─── 自動載入（首頁預設：台指期近三個月日盤）────────────────────────────────

if not st.session_state["auto_loaded"]:
    with st.spinner("載入台指期近三個月日盤資料..."):
        _df, _stats, _err = run_query(
            data_type    = "期貨",
            symbol       = DEFAULT_FUTURES_PRODUCT,
            product      = DEFAULT_FUTURES_PRODUCT,
            session_type = DEFAULT_SESSION,
            start_date   = today - timedelta(days=DEFAULT_PERIOD_DAYS - 1),
            end_date     = today,
        )
    st.session_state["result_df"]   = _df
    st.session_state["summary"]     = _stats
    st.session_state["error_msg"]   = _err
    st.session_state["auto_loaded"] = True
    st.session_state["query_meta"]  = {
        "data_type":    "期貨",
        "symbol":       DEFAULT_FUTURES_PRODUCT,
        "session_type": DEFAULT_SESSION,
        "start_date":   today - timedelta(days=DEFAULT_PERIOD_DAYS - 1),
        "end_date":     today,
    }

# ─── 查詢按鈕觸發 ────────────────────────────────────────────────────────────

if query_btn or refresh_btn:
    # 「重整」清掉抓取快取，強制重新向來源抓取最新資料（與「查詢」的差異）
    if refresh_btn:
        _cached_fetch_stock.clear()
        _cached_fetch_futures.clear()
        _sync_tx.clear()
    # 驗證日期
    if start_date > end_date:
        st.session_state["error_msg"] = "開始日期不可晚於結束日期"
    else:
        _label = symbol if data_type == "股票" else f"{product}（{FUTURES_PRODUCTS.get(product, '')}）"
        with st.spinner(f"查詢 {_label} 資料中..."):
            _df, _stats, _err = run_query(
                data_type    = data_type,
                symbol       = symbol,
                product      = product or DEFAULT_FUTURES_PRODUCT,
                session_type = session_type,
                start_date   = start_date,
                end_date     = end_date,
            )
        st.session_state["result_df"]  = _df
        st.session_state["summary"]    = _stats
        st.session_state["error_msg"]  = _err
        st.session_state["query_meta"] = {
            "data_type":    data_type,
            "symbol":       symbol,
            "session_type": session_type,
            "start_date":   start_date,
            "end_date":     end_date,
        }

# ─── 主畫面 ──────────────────────────────────────────────────────────────────

# 標題列
title_col, _ = st.columns([3, 1])
with title_col:
    st.markdown("# 台股／台灣期貨　日振幅分析系統")
    meta = st.session_state.get("query_meta", {})
    if meta:
        cap_parts = []
        if meta.get("data_type") == "股票":
            cap_parts.append(f"股票 **{meta['symbol']}**")
        else:
            sym_label = FUTURES_PRODUCTS.get(meta.get("symbol", ""), meta.get("symbol", ""))
            cap_parts.append(f"期貨 **{meta['symbol']}**（{sym_label}）　{meta.get('session_type', '')}")
        sd = meta.get("start_date")
        ed = meta.get("end_date")
        if sd and ed:
            cap_parts.append(f"{sd.strftime('%Y/%m/%d')} ～ {ed.strftime('%Y/%m/%d')}")
        st.caption("　｜　".join(cap_parts))

st.markdown("---")

# 錯誤或警告訊息
if st.session_state["error_msg"]:
    st.error(f"⚠️ {st.session_state['error_msg']}")

# 顯示結果
result_df: pd.DataFrame | None = st.session_state["result_df"]
summary:   dict | None         = st.session_state["summary"]

if result_df is not None and not result_df.empty and summary is not None:

    for warning in summary.get("warnings", []):
        st.warning(warning)
    if meta.get("symbol") == "TX" and meta.get("data_type") == "期貨":
        st.caption(f"台指期資料截至 {result_df['trade_date'].max():%Y/%m/%d}，"
                   "夜盤依所屬交易日列示。連續盤使用同一交易日的日夜盤，換月時兩盤合約可能不同。")

    # ── 統計卡片（4 欄）──────────────────────────────────────────────────────
    c1, c2, c3, c4 = st.columns(4)

    with c1:
        val = f"{summary['max_amp']:.2f}" if summary["max_amp"] is not None else "—"
        sub = summary.get("max_date") or ""
        st.metric(label="🔺　最高振幅", value=val, delta=sub, delta_color="off")

    with c2:
        val = f"{summary['min_amp']:.2f}" if summary["min_amp"] is not None else "—"
        sub = summary.get("min_date") or ""
        st.metric(label="🔻　最低振幅", value=val, delta=sub, delta_color="off")

    with c3:
        val = f"{summary['avg_amp']:.2f}" if summary["avg_amp"] is not None else "—"
        st.metric(label="📊　平均振幅", value=val)

    with c4:
        st.metric(label="📅　交易日數", value=f"{summary['data_count']} 天")

    st.markdown("---")

    # ── 圖表區 ───────────────────────────────────────────────────────────────
    chart_col, ctrl_col = st.columns([6, 1])
    with ctrl_col:
        chart_type = st.radio(
            "圖表類型",
            ["折線圖", "長條圖"],
            index=0,
            label_visibility="visible",
        )
    with chart_col:
        fig = build_chart(result_df, chart_type)
        st.plotly_chart(fig, use_container_width=True)

    st.markdown("---")

    # ── 每日明細表 ───────────────────────────────────────────────────────────
    detail_col, dl_col = st.columns([5, 1])
    with detail_col:
        st.subheader("每日明細")
    with dl_col:
        st.markdown("")  # 垂直對齊用

    display_df = format_display_df(result_df)

    st.dataframe(
        display_df,
        use_container_width=True,
        hide_index=True,
        column_config={
            "日期":    st.column_config.TextColumn("日期",    width="medium"),
            "商品代號": st.column_config.TextColumn("商品代號", width="small"),
            "交易時段": st.column_config.TextColumn("交易時段", width="small"),
            "最高價":  st.column_config.NumberColumn("最高價",  format="%.2f"),
            "最低價":  st.column_config.NumberColumn("最低價",  format="%.2f"),
            "收盤價":  st.column_config.NumberColumn("收盤價",  format="%.2f"),
            "日振幅":  st.column_config.NumberColumn("日振幅",  format="%.2f"),
        },
    )

    # ── 下載 CSV ─────────────────────────────────────────────────────────────
    sym_label  = result_df["symbol"].iloc[0]
    ses_label  = result_df["session"].iloc[0]
    sd_label   = meta.get("start_date", today - timedelta(days=DEFAULT_PERIOD_DAYS - 1))
    ed_label   = meta.get("end_date", today)
    filename   = f"{sym_label}_{ses_label}_{sd_label}_{ed_label}.csv"

    csv_bytes = display_df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig")

    st.download_button(
        label    = "⬇️  下載 CSV",
        data     = csv_bytes,
        file_name= filename,
        mime     = "text/csv",
    )

elif result_df is not None and result_df.empty and not st.session_state["error_msg"]:
    st.warning("⚠️ 查無資料，請調整日期區間或確認商品代號")

elif result_df is None and not st.session_state["error_msg"]:
    st.info("請在左側設定查詢條件後，按下「查詢」按鈕")


@st.fragment(run_every=3600)
def _refresh_tx_store():
    # 有連線的頁面每小時更新資料庫，不改動使用者正在看的查詢區間。
    if meta.get("data_type") == "期貨" and meta.get("symbol") == "TX":
        try:
            messages = _sync_tx()
        except DataFetchError as exc:
            messages = [str(exc)]
        for message in messages:
            if summary and message not in summary.get("warnings", []):
                st.warning(message)


_refresh_tx_store()
