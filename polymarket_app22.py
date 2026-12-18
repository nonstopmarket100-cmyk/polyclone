import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v22)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v22.json"
GAMMA_BASE = "https://" + "gamma-api.polymarket.com"
CLOB_BASE = "https://" + "clob.polymarket.com"
COINBASE_BASE = "https://" + "api.exchange.coinbase.com"
DATA_API_BASE = "https://" + "data-api.polymarket.com"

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
        "closed_pnl": 0.0,
        "rewards_earned": 0.0,
        "wins": 0,
        "losses": 0,
        "positions": {},
        "history": [],
        "running": False,
        "min_lot": 14.0,
        "max_lot": 38.0,
        "max_entry_price": 0.80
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

st.title("₿ Polyclone: Строгий фильтр Coinbase & Контроль разворотов (v22)")

tab1, tab2 = st.tabs(["⚡ Мейкер-движок BTC 5m (v22)", "🧬 Авто-калибратор кошелька"])

def get_coinbase_btc():
    try:
        r = requests.get(f"{COINBASE_BASE}/products/BTC-USD/candles", params={"granularity": 60}, timeout=2.5)
        if r.status_code == 200:
            candles = r.json()
            if candles and len(candles) >= 2:
                last_close = float(candles[0][4])
                last_open = float(candles[0][3])
                prev_close = float(candles[1][4])
                delta_1m = last_close - last_open
                delta_2m = last_close - prev_close
                return last_close, round(delta_1m, 2), round(delta_2m, 2)
    except Exception:
        pass
    return None, 0.0, 0.0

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

def get_maker_quote(token_id, fallback_price):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2.5)
        if r.status_code == 200:
            book = r.json()
            bids = [float(b["price"]) for b in book.get("bids", []) if 0.05 <= float(b["price"]) <= 0.98]
            asks = [float(a["price"]) for a in book.get("asks", []) if 0.06 <= float(a["price"]) <= 0.99]
            best_bid = max(bids) if bids else max(0.05, round(fallback_price - 0.02, 2))
            best_ask = min(asks) if asks else min(0.99, round(fallback_price + 0.02, 2))
            if best_ask - best_bid >= 0.02:
                maker_price = round(best_bid + 0.01, 3)
            else:
                maker_price = round(best_bid, 3)
            return maker_price, best_bid, best_ask
    except Exception:
        pass
    p = round(max(0.05, min(0.98, fallback_price - 0.01)), 3)
    return p, p, round(min(0.99, p + 0.02), 3)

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

def get_phase_budget_cap(sec_left, round_limit):
    elapsed = 300 - sec_left
    if elapsed <= 90:
        return round_limit * 0.35, "Фаза 1: Старт (35%)"
    elif elapsed <= 190:
        return round_limit * 0.80, "Фаза 2: Набор (80%)"
    else:
        return round_limit * 1.00, "Фаза 3: Финиш / Хедж (100%)"

def run_v22_tick(state, round_limit, max_entry_price, min_impulse):
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")
    btc_price, btc_d1, btc_d2 = get_coinbase_btc()

    for pid in list(state["positions"].keys()):
        pos = state["positions"][pid]
        if now_ts - pos.get("end_ts", now_ts + 999) >= 35:
            real_win = check_real_winner(pos.get("slug", ""))
            if real_win is None:
                if now_ts - pos.get("end_ts", now_ts) < 120:
                    continue
                real_win = "Up" if pos["up_shares"] >= pos["down_shares"] else "Down"
            payout = pos["up_shares"] if real_win == "Up" else pos["down_shares"]
            pnl = round(payout - pos["spent"], 2)
            state["balance"] += payout
            state["closed_pnl"] = round(state.get("closed_pnl", 0.0) + pnl, 2)
            if pnl >= 0:
                state["wins"] = state.get("wins", 0) + 1
            else:
                state["losses"] = state.get("losses", 0) + 1
            state["history"].insert(0, {
                "time": now_str,
                "market": pos["question"][:30],
                "action": f"REDEEM ({real_win})",
                "usdc": round(payout, 2),
                "price": 1.0,
                "rew": 0.0,
                "pnl": pnl,
                "btc_1m": btc_d1
            })
            del state["positions"][pid]

    markets = get_live_btc_5m_markets()
    if not markets:
        return

    target = markets[0]
    m_id = target["id"]
    sec_left = target["sec_left"]
    if sec_left <= 12 or sec_left > 294:
        return

    tokens = target["tokens"]
    up_p, _, _ = get_maker_quote(tokens[0], target["prices"][0]) if len(tokens) > 0 else (target["prices"][0], 0, 0)
    down_p, _, _ = get_maker_quote(tokens[1], target["prices"][1]) if len(tokens) > 1 else (target["prices"][1], 0, 0)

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

    phase_cap, _ = get_phase_budget_cap(sec_left, round_limit)
    rem_limit = phase_cap - pos["spent"]
    if rem_limit < 8.0 or state["balance"] < 8.0:
        return

    elapsed = 300 - sec_left
    side = None
    price = 0.0
    action_tag = ""

    # 1. Парный старт только в первые 75 сек по адекватным ценам
    if elapsed <= 75 and pos["up_shares"] == 0 and 0.18 <= up_p <= 0.62:
        side, price, action_tag = "Up", up_p, "MAKER_START"
    elif elapsed <= 75 and pos["down_shares"] == 0 and 0.18 <= down_p <= 0.62:
        side, price, action_tag = "Down", down_p, "MAKER_START"
    else:
        total_sh = pos["up_shares"] + pos["down_shares"]
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_price = up_p if min_side == "Up" else down_p
        min_ratio = (min(pos["up_shares"], pos["down_shares"]) / total_sh) if total_sh > 0 else 0.0

        # 2. Дешевый хедж при сильном перекосе (<= 0.26)
        if total_sh > 0 and min_ratio < 0.25 and 0.07 <= min_price <= 0.26:
            side, price, action_tag = min_side, min_price, "MAKER_HEDGE"
        # 3. Основной набор лидера ТОЛЬКО до 110 сек до конца и строго по импульсу Coinbase
        elif sec_left >= 110:
            if up_p >= 0.52 and up_p <= max_entry_price and btc_d1 >= min_impulse:
                side, price, action_tag = "Up", up_p, "MAKER_PUSH"
            elif down_p >= 0.52 and down_p <= max_entry_price and btc_d1 <= -min_impulse:
                side, price, action_tag = "Down", down_p, "MAKER_PUSH"

    if not side:
        return

    min_l = float(state.get("min_lot", 14.0))
    max_l = float(state.get("max_lot", 38.0))
    if action_tag == "MAKER_HEDGE":
        raw_usdc = round(random.uniform(min_l, min(26.0, max_l)), 2)
    else:
        raw_usdc = round(random.uniform(min_l, max_l), 2)

    actual_usdc = round(min(raw_usdc, rem_limit, state["balance"]), 2)
    if actual_usdc < 6.0:
        return

    shares = round(actual_usdc / price, 2)
    rebate = round(actual_usdc * 0.0025, 3)

    state["balance"] = round(state["balance"] - actual_usdc + rebate, 3)
    state["rewards_earned"] = round(state.get("rewards_earned", 0.0) + rebate, 3)
    pos["spent"] = round(pos["spent"] + actual_usdc, 2)
    if side == "Up":
        pos["up_shares"] = round(pos["up_shares"] + shares, 2)
    else:
        pos["down_shares"] = round(pos["down_shares"] + shares, 2)

    state["history"].insert(0, {
        "time": now_str,
        "market": target["question"][:30],
        "action": f"{action_tag} {side}",
        "usdc": actual_usdc,
        "price": price,
        "rew": rebate,
        "pnl": 0.0,
        "btc_1m": btc_d1
    })

with tab1:
    c1, c2, c3, c4 = st.columns(4)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 50.0, 5000.0, 250.0, step=25.0)
    max_entry_price = c2.slider("Макс. цена входа", 0.65, 0.90, float(state.get("max_entry_price", 0.80)), 0.01)
    min_impulse = c3.number_input("Мин. импульс BTC 1m ($)", 0.0, 50.0, 3.0, step=1.0)
    tick_sec = c4.number_input("Интервал тика (сек)", 3, 20, 6)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить v22", use_container_width=True):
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
        state["closed_pnl"] = 0.0
        state["rewards_earned"] = 0.0
        state["wins"] = 0
        state["losses"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    start_bal = state.get("start_balance", 5000.0)
    closed_pnl = state.get("closed_pnl", 0.0)
    rewards = state.get("rewards_earned", 0.0)
    total_bank = start_bal + closed_pnl + rewards
    btc_p, btc_d1, btc_d2 = get_coinbase_btc()

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("💰 Итоговый банк (после закрытых)", f"${total_bank:,.2f}", f"{closed_pnl + rewards:+.2f}$")
    m2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"В работе: ${max(0.0, total_bank - state['balance']):.2f}")
    m3.metric("🎁 Мейкер Rewards (0% fee)", f"+${rewards:.2f}", f"Раунды: {state.get('wins', 0)}W / {state.get('losses', 0)}L")
    m4.metric("₿ Coinbase BTC/USD", f"${btc_p:,.2f}" if btc_p else "Подключение...", f"1m: {btc_d1:+.2f}$ | 2m: {btc_d2:+.2f}$")

    markets = get_live_btc_5m_markets()
    if markets:
        sec_left = markets[0]["sec_left"]
        mins, secs = divmod(sec_left, 60)
        cap_now, phase_name = get_phase_budget_cap(sec_left, round_limit)
        st.markdown(f"### ⏱ Таймер раунда: `{mins:02d}:{secs:02d}` | {phase_name} (доступно до `${cap_now:.0f}`)")
        st.progress(max(0.0, min(1.0, (300 - sec_left) / 300.0)))
        df_m = pd.DataFrame(markets)[["question", "prices", "sec_left"]]
        df_m.columns = ["Рынок", "Цены [Up, Down]", "Осталось сек"]
        st.dataframe(safe_df(df_m), use_container_width=True)

    if state["positions"]:
        st.subheader("📊 Позиции в работе")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал сделок и выплат (v22)")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

    if state["running"]:
        run_v22_tick(state, round_limit, max_entry_price, min_impulse)
        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("🧬 Авто-калибратор по кошельку Polymarket")
    target_wallet = st.text_input("Адрес кошелька (0x...)", "0x71a70f24538d885d1b45f9cea158a2cdf2e56fcf")
    if st.button("🔍 Обновить параметры по сделкам кошелька"):
        try:
            r = requests.get(f"{DATA_API_BASE}/trades", params={"user": target_wallet, "limit": 100}, timeout=5)
            if r.status_code == 200:
                trades = r.json()
                if trades:
                    df_t = pd.DataFrame(trades)
                    df_t["size"] = pd.to_numeric(df_t.get("size", 0), errors="coerce")
                    df_t["price"] = pd.to_numeric(df_t.get("price", 0), errors="coerce")
                    df_t["usdc"] = (df_t["size"] * df_t["price"]).round(2)
                    valid = df_t[(df_t["usdc"] >= 3.0) & (df_t["usdc"] <= 500.0)]
                    if not valid.empty:
                        q25 = round(float(valid["usdc"].quantile(0.25)), 1)
                        q75 = round(float(valid["usdc"].quantile(0.75)), 1)
                        state["min_lot"] = max(8.0, min(q25, 25.0))
                        state["max_lot"] = max(25.0, min(q75, 65.0))
                        save_state(state)
                        st.success(f"Калибровка выполнена: лоты ${state['min_lot']} – ${state['max_lot']}")
                    st.dataframe(safe_df(df_t.head(20)), use_container_width=True)
        except Exception as e:
            st.error(f"Ошибка запроса: {e}")
