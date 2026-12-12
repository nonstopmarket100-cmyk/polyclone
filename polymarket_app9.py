import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v9)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v9.json"
GAMMA_BASE = "https://" + "gamma-api.polymarket.com"
CLOB_BASE = "https://" + "clob.polymarket.com"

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
        "balance": 5000.0,
        "start_balance": 5000.0,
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

st.title("₿ Polyclone: Клон BTC 5m (v9 Рабочий)")

tab1, tab2 = st.tabs(["⚡ Торговый движок BTC 5m", "🔍 Анализатор логов Polygonscan (CSV)"])

def get_live_btc_5m_markets():
    now_ts = int(time.time())
    current_window = (now_ts // 300) * 300
    found = []

    for window_ts in [current_window, current_window + 300]:
        slug = f"btc-updown-5m-{window_ts}"
        try:
            r = requests.get(f"{GAMMA_BASE}/events", params={"slug": slug}, timeout=3)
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

def get_market_price(token_id, fallback_price):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2)
        if r.status_code == 200:
            asks = r.json().get("asks", [])
            valid_asks = [float(a["price"]) for a in asks if 0.08 <= float(a["price"]) <= 0.99]
            if valid_asks:
                best_ask = min(valid_asks)
                # Если в стакане адекватный спред (не дороже индикатива на 15 центов), берем его
                if best_ask <= fallback_price + 0.15:
                    return best_ask
    except Exception:
        pass
    return fallback_price

def check_real_winner(slug):
    try:
        r = requests.get(f"{GAMMA_BASE}/events", params={"slug": slug}, timeout=3)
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

def calc_dynamic_order(phase, price):
    if phase == "START":
        return float(random.choice([10, 15, 20, 25]))
    elif phase == "HEDGE":
        return float(random.choice([15, 20, 25, 30]))
    elif phase == "FINISH":
        return float(random.choice([100, 120, 150]))
    else:
        if price >= 0.75:
            return float(random.choice([50, 60]))
        return float(random.choice([30, 40, 50]))

with tab1:
    c1, c2, c3, c4 = st.columns(4)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 200.0, 10000.0, 2000.0, step=100.0)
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
    if b3.button("🔄 Сброс ($5,000)", use_container_width=True):
        state["balance"] = 5000.0
        state["start_balance"] = 5000.0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    start_bal = state.get("start_balance", 5000.0)
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Баланс", f"${state['balance']:,.2f}", f"{state['balance'] - start_bal:+.2f}$")
    m2.metric("Статус", "🟢 РАБОТАЕТ" if state["running"] else "🔴 СТОП")
    m3.metric("Активных раундов", len(state["positions"]))
    m4.metric("Всего сделок", len(state["history"]))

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
        st.dataframe(safe_df(pd.DataFrame(state["history"][:50])), use_container_width=True)

    if state["running"]:
        now_ts = time.time()
        now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

        for pid in list(state["positions"].keys()):
            pos = state["positions"][pid]
            if now_ts - pos.get("end_ts", now_ts + 999) >= 37:
                real_win = check_real_winner(pos.get("slug", ""))
                if real_win is None:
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

        if markets:
            target = markets[0]
            m_id = target["id"]
            sec_left = target["sec_left"]

            if 9 < sec_left <= 295:
                tokens = target["tokens"]
                up_p = get_market_price(tokens[0], target["prices"][0]) if len(tokens) > 0 else target["prices"][0]
                down_p = get_market_price(tokens[1], target["prices"][1]) if len(tokens) > 1 else target["prices"][1]

                if 0.08 <= up_p <= 0.99 and 0.08 <= down_p <= 0.99:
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
                    phase = "LEADER"

                    if up_p >= finish_g:
                        side, price, phase = "Up", up_p, "FINISH"
                    elif down_p >= finish_g:
                        side, price, phase = "Down", down_p, "FINISH"
                    elif pos["up_shares"] == 0:
                        side, price, phase = "Up", up_p, "START"
                    elif pos["down_shares"] == 0:
                        side, price, phase = "Down", down_p, "START"
                    else:
                        total = pos["up_shares"] + pos["down_shares"]
                        ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0
                        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
                        min_price = up_p if min_side == "Up" else down_p

                        if ratio < hedge_ratio and 0.10 <= min_price <= 0.40:
                            side, price, phase = min_side, min_price, "HEDGE"
                        else:
                            side = "Up" if up_p > down_p else "Down"
