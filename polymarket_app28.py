import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v28 Sniper)", page_icon="🎯", layout="wide")

STATE_FILE = "bot_state_v28.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
COINBASE_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles"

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
        "running": False,
        "wins": 0,
        "losses": 0,
        "last_prices": {},
        "orders_placed": 0,
        "orders_filled": 0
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

st.title("🎯 Polyclone: Снайперский финиш + Арбитраж спреда (v28)")

def get_btc_coinbase_data():
    try:
        r = requests.get(COINBASE_CANDLES, params={"granularity": 60}, timeout=2.5)
        if r.status_code == 200:
            candles = r.json()
            if isinstance(candles, list) and len(candles) >= 6:
                cur_close = float(candles[0][4])
                cur_open = float(candles[0][3])
                # Берем цену ~5 минут назад для оценки отрыва от старта окна
                open_5m = float(candles[4][3])
                delta_1m = cur_close - cur_open
                delta_window = cur_close - open_5m
                return cur_close, delta_1m, delta_window, True
    except Exception:
        pass
    return 0.0, 0.0, 0.0, False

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
                                    "window_ts": window_ts,
                                    "tokens": tokens,
                                    "prices": [float(p) for p in prices]
                                })
        except Exception:
            continue
        if found:
            break
    return found

def get_clob_book_metrics(token_id, fallback_price):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2.5)
        if r.status_code == 200:
            book = r.json()
            bids = [b for b in book.get("bids", []) if 0.02 <= float(b["price"]) <= 0.98]
            asks = [a for a in book.get("asks", []) if 0.02 <= float(a["price"]) <= 0.99]
            best_bid = max((float(b["price"]) for b in bids), default=max(0.02, fallback_price - 0.02))
            best_ask = min((float(a["price"]) for a in asks), default=min(0.99, fallback_price + 0.02))

            ask_depth_usd = 0.0
            for a in sorted(asks, key=lambda x: float(x["price"])):
                p = float(a["price"])
                sz = float(a.get("size", 0))
                if p <= best_ask + 0.02:
                    ask_depth_usd += p * sz

            maker_price = round(min(best_ask - 0.01, best_bid + 0.01), 3)
            if maker_price < best_bid:
                maker_price = round(best_bid, 3)
            if maker_price <= 0.02:
                maker_price = round(fallback_price, 3)

            return maker_price, best_ask, round(ask_depth_usd, 2), True
    except Exception:
        pass
    return round(fallback_price, 3), round(fallback_price, 3), 0.0, False

def check_official_winner(slug):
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

def simulate_realistic_fill(side_key, cur_price, ask_depth_usd, desired_usdc, realistic_mode):
    state["orders_placed"] = state.get("orders_placed", 0) + 1
    prev_p = state.get("last_prices", {}).get(side_key, cur_price)
    state.setdefault("last_prices", {})[side_key] = cur_price

    if realistic_mode and ask_depth_usd > 0:
        max_avail = max(5.0, ask_depth_usd * 0.65)
        desired_usdc = min(desired_usdc, max_avail)

    if realistic_mode:
        # Если цена убежала вверх (цена выросла), мейкер-очередь часто не успевает исполниться
        if cur_price > prev_p + 0.005:
            if random.random() < 0.55:
                return 0.0
        else:
            if random.random() < 0.15:
                return 0.0

    if desired_usdc >= 5.0:
        state["orders_filled"] = state.get("orders_filled", 0) + 1
        return round(desired_usdc, 2)
    return 0.0

with st.sidebar:
    st.header("⚙️ Параметры Снайпера v28")
    round_limit = st.number_input("Лимит на 1 раунд ($)", 50.0, 2000.0, 200.0, step=25.0)
    sniper_sec = st.slider("Окно снайперского финиша (сек)", 45, 130, 95)
    min_btc_gap = st.number_input("Мин. отрыв BTC от старта ($)", 10.0, 150.0, 35.0, step=5.0)
    max_unhedged_risk = st.number_input("Макс. перекос риска ($)", 20.0, 500.0, 65.0, step=5.0)
    max_entry_price = st.slider("Макс. цена входа", 0.65, 0.90, 0.82)
    arb_sum_limit = st.slider("Порог парного арбитража (Up+Down)", 0.92, 0.99, 0.965, step=0.005)
    realistic_fill = st.checkbox("Реалистичный недобор очереди + глубина стакана", value=True)
    tick_sec = st.number_input("Интервал проверки (сек)", 3, 20, 5)

b1, b2, b3 = st.columns(3)
if b1.button("▶️ Запустить Снайпер v28", use_container_width=True):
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
    state["wins"] = 0
    state["losses"] = 0
    state["orders_placed"] = 0
    state["orders_filled"] = 0
    save_state(state)
    st.rerun()

start_bal = state.get("start_balance", 5000.0)
active_spent = sum(p.get("spent", 0.0) for p in state["positions"].values())
closed_bank = state["balance"] + active_spent
net_closed_pnl = closed_bank - start_bal
wins = state.get("wins", 0)
losses = state.get("losses", 0)
placed = state.get("orders_placed", 0)
filled = state.get("orders_filled", 0)
fill_rate = (filled / placed * 100.0) if placed > 0 else 100.0

btc_price, btc_1m, btc_5m_gap, cb_ok = get_btc_coinbase_data()

m1, m2, m3, m4 = st.columns(4)
m1.metric("💰 Итоговый банк (закрытые)", f"${closed_bank:,.2f}", f"{net_closed_pnl:+.2f}$")
m2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"В раунде: -${active_spent:.2f}")
m3.metric("📊 Раунды / Fill Rate", f"{wins}W / {losses}L", f"Исполнение: {fill_rate:.0f}%")
if cb_ok:
    m4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.1f}", f"1m: {btc_1m:+.1f}$ | 5m: {btc_5m_gap:+.1f}$")
else:
    m4.metric("₿ Coinbase BTC/USD", "Нет связи", "Ожидание API")

markets = get_live_btc_5m_markets()
if markets:
    target = markets[0]
    sec_left = target["sec_left"]
    mins, secs = divmod(max(0, int(sec_left)), 60)

    if sec_left > sniper_sec:
        phase_label = f"Фаза 1: Только дешевый арбитраж спреда <= {arb_sum_limit} (лимит 25% = ${round_limit*0.25:.0f})"
    elif sec_left > 15:
        phase_label = f"Фаза 2: 🎯 СНАЙПЕРСКИЙ ФИНИШ (осталось {sec_left} сек, отрыв BTC >= ${min_btc_gap:.0f})"
    else:
        phase_label = "Фаза 3: Стоп-торги перед клирингом"

    t1, t2 = st.columns([1, 3])
    t1.metric("⏱ Таймер раунда", f"{mins:02d}:{secs:02d}", "🟢 АКТИВЕН" if state["running"] else "🔴 ПАУЗА")
    with t2:
        st.write(f"**{target['question']}** — `{phase_label}`")
        st.progress(max(0.0, min(1.0, (300 - sec_left) / 300.0)))
else:
    st.info("Ожидание открытия следующего 5-минутного окна BTC...")

if state["positions"]:
    st.subheader("📊 Активная позиция и контроль риска")
    pos_rows = []
    for pid, p in state["positions"].items():
        min_payout = min(p["up_shares"], p["down_shares"])
        locked_profit = min_payout - p["spent"]
        unhedged_up = max(0.0, p["spent"] - p["down_shares"])
        unhedged_dn = max(0.0, p["spent"] - p["up_shares"])
        pos_rows.append({
            "Раунд": p["question"][:34],
            "Up доли": round(p["up_shares"], 2),
            "Down доли": round(p["down_shares"], 2),
            "Вложено ($)": round(p["spent"], 2),
            "Риск разворота ($)": round(max(unhedged_up, unhedged_dn), 2),
            "Гарант. прибыль ($)": round(locked_profit, 2),
            "Статус защиты": "✅ ПЛЮС ЗАФИКСИРОВАН" if locked_profit > 0 else "🛡️ В РАБОТЕ"
        })
    st.dataframe(safe_df(pd.DataFrame(pos_rows)), use_container_width=True)

if state["history"]:
    st.subheader("📜 Журнал ордеров и официальных выплат")
    st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

if state["running"]:
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

    # 1. Клиринг исключительно по официальному исходу в Gamma API (без угадывания)
    for pid in list(state["positions"].keys()):
        pos = state["positions"][pid]
        if now_ts - pos.get("end_ts", now_ts + 999) >= 35:
            real_win = check_official_winner(pos.get("slug", ""))
            if real_win is None:
                continue

            payout = pos["up_shares"] if real_win == "Up" else pos["down_shares"]
            pnl = payout - pos["spent"]
            state["balance"] += payout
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
                "pnl": round(pnl, 2),
                "btc_gap": round(btc_5m_gap, 1)
            })
            del state["positions"][pid]

    # 2. Логика Снайперского финиша + Арбитража спреда
    if markets:
        target = markets[0]
        m_id = target["id"]
        sec_left = target["sec_left"]

        if 15 < sec_left <= 292:
            tokens = target["tokens"]
            up_m, up_ask, up_depth, up_ok = get_clob_book_metrics(tokens[0], target["prices"][0]) if len(tokens) > 0 else (target["prices"][0], target["prices"][0], 0.0, False)
            dn_m, dn_ask, dn_depth, dn_ok = get_clob_book_metrics(tokens[1], target["prices"][1]) if len(tokens) > 1 else (target["prices"][1], target["prices"][1], 0.0, False)

            if up_ok and dn_ok and 0.05 <= up_m <= 0.98 and 0.05 <= dn_m <= 0.98:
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

                # Проверка 1: Гарантированная прибыль при обоих исходах уже зафиксирована
                min_payout = min(pos["up_shares"], pos["down_shares"])
                is_locked = (min_payout > pos["spent"] + 0.50)

                if not is_locked:
                    side = None
                    price = 0.0
                    depth = 0.0
                    phase = ""
                    desired_usdc = 0.0

                    # ФАЗА 1 (ранняя стадия > sniper_sec): Только дешевый парный арбитраж спреда
                    if sec_left > sniper_sec:
                        phase1_cap = round_limit * 0.25
                        if pos["spent"] < phase1_cap and (up_m + dn_m) <= arb_sum_limit:
                            if pos["up_shares"] <= pos["down_shares"]:
                                side, price, depth, phase = "Up", up_m, up_depth, "ARB_PAIR"
                            else:
                                side, price, depth, phase = "Down", dn_m, dn_depth, "ARB_PAIR"
                            desired_usdc = min(15.0, phase1_cap - pos["spent"])

                    # ФАЗА 2 (Снайперский финиш <= sniper_sec): Вход только при четком отрыве BTC
                    else:
                        leader_side = "Up" if up_m > dn_m else "Down"
                        leader_price = up_m if leader_side == "Up" else dn_m
                        leader_depth = up_depth if leader_side == "Up" else dn_depth

                        hedge_side = "Down" if leader_side == "Up" else "Up"
                        hedge_price = dn_m if hedge_side == "Up" else up_m
                        hedge_depth = dn_depth if hedge_side == "Up" else up_depth

                        # Текущий незахеджированный риск на случай разворота против лидера
                        leader_shares = pos["up_shares"] if leader_side == "Up" else pos["down_shares"]
                        hedge_shares = pos["down_shares"] if leader_side == "Up" else pos["up_shares"]
                        reversal_risk = max(0.0, pos["spent"] - hedge_shares)

                        # Проверяем подтверждение отрыва BTC от старта окна и минутной свечи
                        btc_confirms_up = (not cb_ok) or (btc_5m_gap >= min_btc_gap and btc_1m >= -2.0)
                        btc_confirms_dn = (not cb_ok) or (btc_5m_gap <= -min_btc_gap and btc_1m <= 2.0)
                        confirmed = (leader_side == "Up" and btc_confirms_up) or (leader_side == "Down" and btc_confirms_dn)

                        # Если перекос риска превысил порог, сначала добираем дешевый хедж
                        if reversal_risk >= max_unhedged_risk and 0.05 <= hedge_price <= 0.28:
                            side, price, depth, phase = hedge_side, hedge_price, hedge_depth, "RISK_HEDGE"
                            desired_usdc = float(random.choice([10, 14, 18]))
                        elif confirmed and 0.54 <= leader_price <= max_entry_price:
                            side, price, depth, phase = leader_side, leader_price, leader_depth, "SNIPER_PUSH"
                            desired_usdc = float(random.choice([20, 25, 32]))

                    rem_limit = round_limit - pos["spent"]
                    if side and rem_limit >= 5.0 and state["balance"] >= 5.0 and desired_usdc >= 5.0:
                        raw_usdc = min(desired_usdc, rem_limit, state["balance"])
                        actual_usdc = simulate_realistic_fill(f"{m_id}_{side}", price, depth, raw_usdc, realistic_fill)
                        if actual_usdc >= 5.0:
                            shares = round(actual_usdc / price, 2)
                            state["balance"] -= actual_usdc
                            pos["spent"] += actual_usdc
                            if side == "Up":
                                pos["up_shares"] += shares
                            else:
                                pos["down_shares"] += shares

                            state["history"].insert(0, {
                                "time": now_str,
                                "market": target["question"][:30],
                                "action": f"{phase} {side}",
                                "usdc": round(actual_usdc, 2),
                                "price": round(price, 3),
                                "pnl": 0.0,
                                "btc_gap": round(btc_5m_gap, 1)
                            })

    save_state(state)
    time.sleep(tick_sec)
    st.rerun()
