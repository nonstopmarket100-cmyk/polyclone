import streamlit as st
import pandas as pd
import requests
import time
import json
import os
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v7)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v7.json"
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
    return {"balance": 5000.0, "start_balance": 5000.0, "positions": {}, "history": [], "running": False}

def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

if "state" not in st.session_state:
    st.session_state.state = load_state()
state = st.session_state.state

st.title("₿ Polyclone: Симулятор BTC 5m (v7 Live)")

def get_live_btc_5m():
    now_ts = int(time.time())
    win_ts = (now_ts // 300) * 300
    for ts in [win_ts, win_ts + 300]:
        slug = f"btc-updown-5m-{ts}"
        try:
            r = requests.get(f"{GAMMA_BASE}/events", params={"slug": slug}, timeout=3)
            if r.status_code == 200 and r.json():
                ev = r.json()[0]
                for m in ev.get("markets", []):
                    if not m.get("closed"):
                        end_ts = ts + 300
                        if end_ts - now_ts > 0:
                            return {
                                "id": str(m.get("id")),
                                "slug": slug,
                                "question": m.get("question", slug),
                                "sec_left": end_ts - now_ts,
                                "end_ts": end_ts,
                                "tokens": json.loads(m.get("clobTokenIds", "[]")),
                                "prices": [float(p) for p in json.loads(m.get("outcomePrices", '["0.5","0.5"]'))]
                            }
        except Exception:
            continue
    return None

def get_price(token_id, fallback):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2)
        if r.status_code == 200:
            asks = r.json().get("asks", [])
            if asks:
                best = min(float(a["price"]) for a in asks)
                if 0.02 <= best <= 0.98:
                    return best
    except Exception:
        pass
    return fallback

def check_winner(slug):
    try:
        r = requests.get(f"{GAMMA_BASE}/events", params={"slug": slug}, timeout=3)
        if r.status_code == 200 and r.json():
            m = r.json()[0].get("markets", [])[0]
            p = [float(x) for x in json.loads(m.get("outcomePrices", '["0.5","0.5"]'))]
            if p[0] >= 0.99:
                return "Up"
            if p[1] >= 0.99:
                return "Down"
    except Exception:
        pass
    return None

c1, c2, c3, c4, c5 = st.columns(5)
lot_usdc = c1.number_input("Ордер ($)", 5.0, 500.0, 50.0, step=5.0)
round_limit = c2.number_input("Лимит раунда ($)", 100.0, 10000.0, 2000.0, step=100.0)
tick_sec = c3.number_input("Тик (сек)", 3, 30, 6)
hedge_ratio = c4.slider("Хедж", 0.10, 0.50, 0.35)
finish_g = c5.slider("Добивание", 0.85, 0.99, 0.94)

b1, b2, b3 = st.columns(3)
if b1.button("▶️ Старт", use_container_width=True):
    state["running"] = True
    save_state(state)
    st.rerun()
if b2.button("⏸ Стоп", use_container_width=True):
    state["running"] = False
    save_state(state)
    st.rerun()
if b3.button("🔄 Сброс ($5,000)", use_container_width=True):
    state.update({"balance": 5000.0, "start_balance": 5000.0, "positions": {}, "history": []})
    save_state(state)
    st.rerun()

m1, m2, m3, m4 = st.columns(4)
m1.metric("Баланс", f"${state['balance']:,.2f}", f"{state['balance'] - state.get('start_balance', 5000.0):+.2f}$")
m2.metric("Статус", "🟢 РАБОТАЕТ" if state["running"] else "🔴 СТОП")
m3.metric("Позиций", len(state["positions"]))
m4.metric("Сделок", len(state["history"]))

target = get_live_btc_5m()
if target:
    tokens = target["tokens"]
    up_p = get_price(tokens[0], target["prices"][0]) if len(tokens) > 0 else target["prices"][0]
    down_p = get_price(tokens[1], target["prices"][1]) if len(tokens) > 1 else target["prices"][1]
    st.info(f"📡 **{target['question']}** | Осталось: **{target['sec_left']} сек** | Стакан: Up=**{up_p:.3f}**, Down=**{down_p:.3f}**")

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
            win = check_winner(pos.get("slug", ""))
            if win is None:
                if now_ts - pos.get("end_ts", now_ts) < 120:
                    continue
                win = "Up" if pos["up_shares"] >= pos["down_shares"] else "Down"
            payout = pos["up_shares"] if win == "Up" else pos["down_shares"]
            state["balance"] += payout
            state["history"].insert(0, {
                "time": now_str, "market": pos["question"][:30],
                "action": f"REDEEM ({win})", "usdc": round(payout, 2),
                "price": 1.0, "pnl": round(payout - pos["spent"], 2)
            })
            del state["positions"][pid]

    if target and 9 < target["sec_left"] <= 295:
        m_id = target["id"]
        if m_id not in state["positions"]:
            state["positions"][m_id] = {
                "slug": target["slug"], "question": target["question"],
                "up_shares": 0.0, "down_shares": 0.0, "spent": 0.0, "end_ts": target["end_ts"]
            }
        pos = state["positions"][m_id]
        side, price, order_usdc, is_fin = None, 0.0, lot_usdc, False

        if up_p >= finish_g:
            side, price, is_fin = "Up", up_p, True
        elif down_p >= finish_g:
            side, price, is_fin = "Down", down_p, True
        elif pos["up_shares"] == 0:
            side, price = "Up", up_p
        elif pos["down_shares"] == 0:
            side, price = "Down", down_p
        else:
            tot = pos["up_shares"] + pos["down_shares"]
            ratio = min(pos["up_shares"], pos["down_shares"]) / tot if tot > 0 else 0
            min_s = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
            min_p = up_p if min_s == "Up" else down_p
            if ratio < hedge_ratio and min_p <= 0.45:
                side, price, order_usdc = min_s, min_p, round(lot_usdc * 0.75, 2)
            else:
                side = "Up" if up_p > down_p else "Down"
                price = up_p if side == "Up" else down_p

        max_all = round_limit if is_fin else round_limit * 0.90
        rem = max_all - pos["spent"]
        if side and 0.02 <= price <= 0.99 and rem >= 5.0 and state["balance"] >= 5.0:
            act = min(order_usdc, rem, state["balance"])
            sh = round(act / price, 2)
            state["balance"] -= act
            pos["spent"] += act
            if side == "Up":
                pos["up_shares"] += sh
            else:
                pos["down_shares"] += sh
            state["history"].insert(0, {
                "time": now_str, "market": target["question"][:30],
                "action": f"{'FINISH' if is_fin else 'BUY'} {side}",
                "usdc": round(act, 2), "price": round(price, 3), "pnl": 0.0
            })

    save_state(state)
    time.sleep(tick_sec)
    st.rerun()
