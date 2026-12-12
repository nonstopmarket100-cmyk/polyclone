import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m Bot", page_icon="₿", layout="wide")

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

st.title("₿ Polyclone: Симулятор BTC 5m & Анализатор")

tab1, tab2 = st.tabs(["⚡ Симулятор BTC 5m (CLOB API)", "🔍 Анализатор логов Polygonscan (CSV)"])

def get_live_btc_5m_markets():
    """Прямой поиск текущих 5-минутных рынков строго по Bitcoin"""
    now_ts = int(time.time())
    current_window = (now_ts // 300) * 300
    found = []

    for window_ts in [current_window, current_window + 300]:
        slug = f"btc-updown-5m-{window_ts}"
        try:
            url = f"https://polymarket.com{slug}"
            r = requests.get(url, timeout=3)
            if r.status_code == 200:
                data = r.json()
                if data and isinstance(data, list):
                    ev = data[0]
                    for m in ev.get("markets", []):
                        if not m.get("closed"):
                            tokens = json.loads(m.get("clobTokenIds", "[]"))
                            prices = json.loads(m.get("outcomePrices", '["0.5","0.5"]'))
                            end_ts = window_ts + 300
                            sec_left = end_ts - now_ts
                            if sec_left > 0:
                                found.append({
                                    "id": str(m.get("id")),
                                    "slug": slug,
                                    "question": m.get("question", ev.get("title", slug)),
                                    "sec_left": sec_left,
                                    "end_ts": end_ts,
                                    "tokens": tokens,
                                    "prices": [float(p) for p in prices]
                                })
        except Exception:
            continue
        if found:
            break
    return found

def get_best_ask(token_id, fallback_price):
    """Чтение лучшей цены продажи (best ask) из реального стакана CLOB"""
    try:
        url = f"https://polymarket.com{token_id}"
        r = requests.get(url, timeout=2)
        if r.status_code == 200:
            asks = r.json().get("asks", [])
            if asks:
                return min(float(a["price"]) for a in asks)
    except Exception:
        pass
    return fallback_price

def check_real_winner(slug):
    """Запрос фактического победителя закрытого 5-минутного раунда BTC"""
    try:
        url = f"https://polymarket.com{slug}"
        r = requests.get(url, timeout=3)
        if r.status_code == 200:
            data = r.json()
            if data and isinstance(data, list):
                markets = data[0].get("markets", [])
                if markets:
                    prices = [float(p) for p in json.loads(markets[0].get("outcomePrices", '["0.5","0.5"]'))]
                    if prices[0] >= 0.99:
                        return "Up"
                    elif prices[1] >= 0.99:
                        return "Down"
    except Exception:
        pass
    return None

with tab1:
    c1, c2, c3, c4 = st.columns(4)
    lot_usdc = c1.number_input("Размер ордера ($)", 5.0, 500.0, 50.0, step=5.0)
    tick_sec = c2.number_input("Интервал тика (сек)", 3, 30, 6)
    hedge_ratio = c3.slider("Порог хеджа", 0.10, 0.50, 0.35)
    finish_g = c4.slider("Добивание (FINISH_G)", 0.85, 0.99, 0.94)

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

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Баланс", f"${state['balance']:,.2f}", f"{state['balance'] - 2000:+.2f}$")
    m2.metric("Статус", "🟢 РАБОТАЕТ" if state["running"] else "🔴 СТОП")
    m3.metric("Активных раундов", len(state["positions"]))
    m4.metric("Сделок", len(state["history"]))

    markets = get_live_btc_5m_markets()
    if markets:
        st.subheader("📡 Текущий 5-минутный раунд BTC")
        df_m = pd.DataFrame(markets)[["question", "prices", "sec_left"]]
        df_m.columns = ["Рынок", "Цены [Up, Down]", "Осталось сек"]
        st.dataframe(safe_df(df_m), use_container_width=True)
    else:
        st.warning("Ожидание ответа от Gamma API по рынку BTC 5m...")

    if state["positions"]:
        st.subheader("📊 Позиции в работе")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал ордеров и выплат")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:40])), use_container_width=True)

    if state["running"]:
        now_ts = time.time()
        now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

        # 1. Реальный клиринг (Redeem через 37 сек после закрытия раунда)
        for pid in list(state["positions"].keys()):
            pos = state["positions"][pid]
            if now_ts - pos.get("end_ts", now_ts + 999) >= 37:
                real_win = check_real_winner(pos.get("slug", ""))
                if real_win is None:
                    # Если API еще не обновил исход, ждем следующий тик (до 120 сек)
                    if now_ts - pos.get("end_ts", now_ts) < 120:
                        continue
                    real_win = "Up" if pos["up_shares"] >= pos["down_shares"] else "Down"

                payout = pos["up_shares"] if real_win == "Up" else pos["down_shares"]
                pnl = payout - pos["spent"]
                state["balance"] += payout
                state["history"].insert(0, {
                    "time": now_str,
                    "market": pos["question"][:32],
                    "action": f"REDEEM ({real_win})",
                    "usdc": round(payout, 2),
                    "price": 1.0,
                    "pnl": round(pnl, 2)
                })
                del state["positions"][pid]

        # 2. Торговля строго по текущему раунду BTC
        if markets:
            target = markets[0]
            m_id = target["id"]
            sec_left = target["sec_left"]

            # Стоп новых покупок за 9 сек до конца раунда
            if sec_left > 9:
                tokens = target["tokens"]
                up_p = get_best_ask(tokens[0], target["prices"][0]) if len(tokens) > 0 else target["prices"][0]
                down_p = get_best_ask(tokens[1], target["prices"][1]) if len(tokens) > 1 else target["prices"][1]

                if m_id not in state["positions"]:
                    state["positions"][m_id] = {
                        "slug": target["slug"],
                        "question": target["question"],
                        "up_shares": 0.0,
                        "down_shares": 0.0,
                        "spent": 0.0,
                        "end_ts": target["end_ts"]
                    }
                pos = state["positions"][m_id]

                side = None
                price = 0.0
                if up_p >= finish_g:
                    side, price = "Up", up_p
                elif down_p >= finish_g:
                    side, price = "Down", down_p
                elif pos["up_shares"] == 0:
                    side, price = "Up", up_p
                elif pos["down_shares"] == 0:
                    side, price = "Down", down_p
                else:
                    total = pos["up_shares"] + pos["down_shares"]
                    ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0
                    if ratio < hedge_ratio:
                        side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
                    else:
                        side = "Up" if up_p > down_p else "Down"
                    price = up_p if side == "Up" else down_p

                if side and 0.03 <= price <= 0.99 and state["balance"] >= lot_usdc:
                    shares = round(lot_usdc / price, 2)
                    state["balance"] -= lot_usdc
                    pos["spent"] += lot_usdc
                    if side == "Up":
                        pos["up_shares"] += shares
                    else:
                        pos["down_shares"] += shares

                    state["history"].insert(0, {
                        "time": now_str,
                        "market": target["question"][:32],
                        "action": f"BUY {side}",
                        "usdc": lot_usdc,
                        "price": round(price, 3),
                        "pnl": 0.0
                    })

        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
