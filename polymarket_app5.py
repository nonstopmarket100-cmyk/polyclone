import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone Bot + Analyzer", page_icon="📈", layout="wide")

STATE_FILE = "bot_state.json"

def safe_df(df):
    if df is None or df.empty:
        return pd.DataFrame()
    df_copy = df.copy()
    for col in df_copy.columns:
        if df_copy[col].dtype == "object":
            df_copy[col] = df_copy[col].astype(str)
    return df_copy

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "balance": 2000.0,
        "positions": {},
        "history": [],
        "running": False
    }

def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

if "state" not in st.session_state:
    st.session_state.state = load_state()
state = st.session_state.state

st.title("🤖 Polyclone: Симулятор & Анализатор")

tab1, tab2 = st.tabs(["⚡ Симулятор (CLOB API)", "🔍 Анализатор логов Polygonscan (CSV)"])

with tab1:
    c1, c2, c3, c4 = st.columns(4)
    lot_usdc = c1.number_input("Размер ордера ($)", 5.0, 500.0, 50.0, step=10.0)
    tick_sec = c2.number_input("Интервал (сек)", 3, 30, 6)
    hedge_ratio = c3.slider("Порог хеджа", 0.10, 0.50, 0.35)
    finish_g = c4.slider("Добивание от цены", 0.85, 0.99, 0.94)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить бота", use_container_width=True):
        state["running"] = True
        save_state(state)
        st.rerun()
    if b2.button("⏸ Остановить", use_container_width=True):
        state["running"] = False
        save_state(state)
        st.rerun()
    if b3.button("🔄 Сброс ($2000)", use_container_width=True):
        state["balance"] = 2000.0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    m1, m2, m3 = st.columns(3)
    m1.metric("Баланс", f"${state['balance']:,.2f}", f"{state['balance'] - 2000:+.2f}$")
    m2.metric("Статус", "🟢 РАБОТАЕТ" if state["running"] else "🔴 СТОП")
    m3.metric("Сделок в журнале", len(state["history"]))

    @st.cache_data(ttl=15)
    def get_markets():
        res = []
        try:
            url = "https://polymarket.com"
            params = {"active": "true", "closed": "false", "limit": 50}
            r = requests.get(url, params=params, timeout=5)
            if r.status_code == 200:
                for ev in r.json():
                    title = ev.get("title", "")
                    if "Up or Down" in title or "5m" in title or "5 min" in title:
                        for m in ev.get("markets", []):
                            if not m.get("closed"):
                                res.append({
                                    "id": str(m.get("id")),
                                    "question": m.get("question", title),
                                    "end_date": m.get("endDate", ""),
                                    "tokens": json.loads(m.get("clobTokenIds", "[]")),
                                    "prices": json.loads(m.get("outcomePrices", '["0.5","0.5"]'))
                                })
        except Exception:
            pass
        return res

    markets = get_markets()
    if markets:
        st.dataframe(safe_df(pd.DataFrame(markets)[["question", "prices", "end_date"]]), use_container_width=True)
    else:
        st.info("Ожидание активных 5-минутных рынков Up/Down...")

    if state["history"]:
        st.subheader("Последние сделки")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:30])), use_container_width=True)

    if state["running"] and markets:
        now = datetime.now(timezone.utc)
        target = markets[0]
        m_id = target["id"]
        prices = [float(x) for x in target["prices"]]
        up_p, down_p = prices[0], prices[1]

        if m_id not in state["positions"]:
            state["positions"][m_id] = {"up": 0.0, "down": 0.0, "spent": 0.0}
        pos = state["positions"][m_id]

        side = "Up" if up_p >= down_p else "Down"
        price = up_p if side == "Up" else down_p
        if 0.03 <= price <= 0.99 and state["balance"] >= lot_usdc:
            shares = round(lot_usdc / price, 2)
            state["balance"] -= lot_usdc
            pos["spent"] += lot_usdc
            if side == "Up":
                pos["up"] += shares
            else:
                pos["down"] += shares
            state["history"].insert(0, {
                "time": now.strftime("%H:%M:%S"),
                "market": target["question"][:35],
                "side": side,
                "usdc": lot_usdc,
                "price": price,
                "shares": shares
            })
            save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("Диагностика и разбор файлов Polygonscan (USDC + ERC-1155)")
    f1 = st.file_uploader("1️⃣ Файл USDC (ERC-20)", type=["csv"])
    f2 = st.file_uploader("2️⃣ Файл долей Yes/No (ERC-1155)", type=["csv"])

    if f1 is not None:
        df1 = pd.read_csv(f1)
        st.markdown(f"### 📁 Анализ: Файл 1 (USDC) ({len(df1)} строк)")
        date_col = next((c for c in df1.columns if "Date" in c or "Time" in c), None)
        val_col = next((c for c in df1.columns if "Value" in c or "Quantity" in c), None)

        if date_col:
            df1["_dt"] = pd.to_datetime(df1[date_col], errors="coerce")
            df1 = df1.dropna(subset=["_dt"]).sort_values("_dt")
            st.write(f"Период дат: от **{df1['_dt'].min()}** до **{df1['_dt'].max()}**")
            diffs = df1["_dt"].diff().dt.total_seconds().dropna()
            round_diffs = diffs[diffs <= 120]
            if not round_diffs.empty:
                st.write(f"⏱ Интервал между сделками внутри раунда: медиана **{round_diffs.median():.1f} сек**, среднее **{round_diffs.mean():.1f} сек**")

        if val_col:
            clean_vals = df1[val_col].astype(str).str.replace(",", "").str.strip()
            num_vals = pd.to_numeric(clean_vals, errors="coerce").dropna()
            if num_vals.median() > 10000:
                usd_vals = (num_vals / 1e6).round(2)
            else:
                usd_vals = num_vals.round(2)
            top_orders = usd_vals.value_counts().head(10).reset_index()
            top_orders.columns = ["Размер ордера ($)", "Кол-во раз"]
            st.dataframe(safe_df(top_orders), use_container_width=True)

    if f2 is not None:
        df2 = pd.read_csv(f2)
        st.markdown(f"### 🎟 Анализ: Файл 2 (ERC-1155 Доли) ({len(df2)} строк)")
        st.dataframe(safe_df(df2.head(30)), use_container_width=True)
