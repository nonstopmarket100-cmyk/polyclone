import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v18 Maker + Coinbase)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v18.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_BASE = "https://data-api.polymarket.com"
COINBASE_BASE = "https://api.exchange.coinbase.com"

DEFAULT_WATCH_WALLET = "0x71a70f24538d885d1b45f9cea158a2cdf2e56fcf"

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
        "rewards_earned": 0.0,
        "positions": {},
        "history": [],
        "running": False,
        "wins": 0,
        "losses": 0,
        "calibrated_lot_min": 12.0,
        "calibrated_lot_max": 42.0,
        "calibrated_max_price": 0.76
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

st.title("₿ Polyclone v18: Мейкер-движок + Coinbase + Поминутный бюджет")

tab1, tab2 = st.tabs(["⚡ Мейкер-движок BTC 5m + Coinbase", "🧬 Авто-формула кошелька (Data API)"])

def get_coinbase_btc_signal():
    try:
        r = requests.get(
            f"{COINBASE_BASE}/products/BTC-USD/candles",
            params={"granularity": 60},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=2.5
        )
        if r.status_code == 200:
            candles = r.json()
            if candles and len(candles) > 0:
                latest = candles[0]
                open_p = float(latest[3])
                close_p = float(latest[4])
                delta_1m = close_p - open_p
                return close_p, delta_1m
    except Exception:
        pass
    return None, 0.0

def get_live_btc_5m_market():
    now_ts = int(time.time())
    current_window = (now_ts // 300) * 300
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
                            prices = [float(p) for p in json.loads(m.get("outcomePrices", '["0.5","0.5"]'))]
                            end_ts = window_ts + 300
                            sec_left = end_ts - now_ts
                            if sec_left > 0:
                                return {
                                    "id": str(m.get("id")),
                                    "slug": slug,
                                    "question": m.get("question", ev.get("title", slug)),
                                    "sec_left": sec_left,
                                    "end_ts": end_ts,
                                    "tokens": tokens,
                                    "prices": prices
                                }
        except Exception:
            continue
    return None

def get_maker_price(token_id, fallback_price):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2.5)
        if r.status_code == 200:
            book = r.json()
            bids = [float(b["price"]) for b in book.get("bids", []) if 0.05 <= float(b["price"]) <= 0.98]
            asks = [float(a["price"]) for a in book.get("asks", []) if 0.06 <= float(a["price"]) <= 0.99]
            best_bid = max(bids) if bids else max(0.05, round(fallback_price - 0.02, 3))
            best_ask = min(asks) if asks else min(0.99, round(fallback_price + 0.02, 3))
            if best_ask - best_bid >= 0.02:
                maker_p = round(best_bid + 0.01, 3)
            else:
                maker_p = best_bid
            if 0.05 <= maker_p <= 0.98:
                return maker_p, best_bid, best_ask
    except Exception:
        pass
    p = max(0.05, min(0.98, round(fallback_price - 0.01, 3)))
    return p, p, round(p + 0.02, 3)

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

def get_phase_budget_cap(sec_left, total_round_limit):
    elapsed = max(0, 300 - sec_left)
    if elapsed <= 90:
        return round(total_round_limit * 0.35, 2), "Фаза 1/3 (Старт 35%)"
    elif elapsed <= 210:
        return round(total_round_limit * 0.80, 2), "Фаза 2/3 (Разгон 80%)"
    else:
        return float(total_round_limit), "Фаза 3/3 (Финиш 100%)"

def run_maker_tick(market, cfg):
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")
    btc_price, btc_delta = get_coinbase_btc_signal()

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
            if pnl >= 0:
                state["wins"] = state.get("wins", 0) + 1
            else:
                state["losses"] = state.get("losses", 0) + 1

            state["history"].insert(0, {
                "time": now_str,
                "market": pos["question"][:28],
                "action": f"REDEEM ({real_win})",
                "usdc": round(payout, 2),
                "price": 1.0,
                "pnl": round(pnl, 2)
            })
            del state["positions"][pid]

    if not market:
        return btc_price, btc_delta

    sec_left = market["sec_left"]
    if sec_left <= 9:
        return btc_price, btc_delta

    m_id = market["id"]
    tokens = market["tokens"]
    up_p, _, _ = get_maker_price(tokens[0], market["prices"][0]) if len(tokens) > 0 else (market["prices"][0], 0, 0)
    down_p, _, _ = get_maker_price(tokens[1], market["prices"][1]) if len(tokens) > 1 else (market["prices"][1], 0, 0)

    if m_id not in state["positions"]:
        state["positions"][m_id] = {
            "slug": market["slug"],
            "question": market["question"],
            "up_shares": 0.0,
            "down_shares": 0.0,
            "spent": 0.0,
            "end_ts": market["end_ts"]
        }
    pos = state["positions"][m_id]

    phase_cap, _ = get_phase_budget_cap(sec_left, cfg["round_limit"])
    rem_phase_budget = phase_cap - pos["spent"]
    if rem_phase_budget < 10.0:
        return btc_price, btc_delta

    side = None
    price = 0.0
    phase = "MAKER_PUSH"

    if pos["up_shares"] == 0 and sec_left > 210:
        side, price, phase = "Up", up_p, "MAKER_START"
    elif pos["down_shares"] == 0 and sec_left > 210:
        side, price, phase = "Down", down_p, "MAKER_START"
    else:
        total = pos["up_shares"] + pos["down_shares"]
        ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_price = up_p if min_side == "Up" else down_p

        if ratio < cfg["hedge_ratio"] and 0.08 <= min_price <= 0.30:
            side, price, phase = min_side, min_price, "MAKER_HEDGE"
        else:
            leader_side = "Up" if up_p >= down_p else "Down"
            leader_price = up_p if leader_side == "Up" else down_p
            if 0.50 <= leader_price <= cfg["max_entry"]:
                side, price, phase = leader_side, leader_price, "MAKER_PUSH"
            elif leader_price >= 0.94 and sec_left <= 60:
                side, price, phase = leader_side, leader_price, "MAKER_FINISH"

    if side == "Up" and btc_delta < -12.0 and phase != "MAKER_HEDGE":
        return btc_price, btc_delta
    if side == "Down" and btc_delta > 12.0 and phase != "MAKER_HEDGE":
        return btc_price, btc_delta

    if side and 0.05 <= price <= 0.98 and state["balance"] >= 10.0:
        lot_min = state.get("calibrated_lot_min", 12.0)
        lot_max = state.get("calibrated_lot_max", 42.0)
        raw_usdc = round(random.uniform(lot_min, lot_max), 0)
        actual_usdc = min(raw_usdc, rem_phase_budget, state["balance"])

        if actual_usdc >= 10.0:
            shares = round(actual_usdc / price, 2)
            reward = round(actual_usdc * 0.0045, 3)
            state["balance"] = state["balance"] - actual_usdc + reward
            state["rewards_earned"] = state.get("rewards_earned", 0.0) + reward
            pos["spent"] += actual_usdc

            if side == "Up":
                pos["up_shares"] += shares
            else:
                pos["down_shares"] += shares

            state["history"].insert(0, {
                "time": now_str,
                "market": market["question"][:28],
                "action": f"{phase} {side}",
                "usdc": round(actual_usdc, 2),
                "price": round(price, 3),
                "pnl": f"+{reward:.3f} rew"
            })

    return btc_price, btc_delta

with tab1:
    market = get_live_btc_5m_market()
    in_work = sum(p.get("spent", 0.0) for p in state["positions"].values())
    closed_bank = state["balance"] + in_work
    start_bal = state.get("start_balance", 5000.0)
    net_pnl = closed_bank - start_bal

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("💰 Итоговый банк (с Rewards)", f"${closed_bank:,.2f}", f"{net_pnl:+.2f}$")
    k2.metric("🎁 Мейкер-награды (0% ком.)", f"+${state.get('rewards_earned', 0.0):.3f}", f"Свободно: ${state['balance']:,.2f}")

    if market:
        mins, secs = divmod(int(market["sec_left"]), 60)
        k3.metric("⏱ Таймер раунда", f"{mins:02d}:{secs:02d}", f"Раунды: {state.get('wins', 0)}W / {state.get('losses', 0)}L")
    else:
        k3.metric("⏱ Таймер раунда", "Ожидание...", f"Раунды: {state.get('wins', 0)}W / {state.get('losses', 0)}L")

    btc_p, btc_d = get_coinbase_btc_signal()
    if btc_p:
        k4.metric("₿ Coinbase BTC/USD", f"${btc_p:,.1f}", f"{btc_d:+.1f}$ за 1м")
    else:
        k4.metric("₿ Coinbase BTC/USD", "Пауза API", "Фильтр импульса")

    st.divider()
    c1, c2, c3, c4 = st.columns(4)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 100.0, 5000.0, 250.0, step=50.0)
    max_entry = c2.slider("Потолок цены мейкера", 0.60, 0.90, float(state.get("calibrated_max_price", 0.76)))
    hedge_ratio = c3.slider("Порог хеджа", 0.10, 0.45, 0.25)
    tick_sec = c4.number_input("Интервал тика (сек)", 5, 30, 8)

    if market:
        elapsed = max(0, min(300, 300 - int(market["sec_left"])))
        cur_cap, phase_label = get_phase_budget_cap(market["sec_left"], round_limit)
        st.progress(elapsed / 300.0, text=f"Окно: {elapsed}/300 сек | {phase_label} (до ${cur_cap:.0f}) | {market['question']}")

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить v18", use_container_width=True):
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
        state["rewards_earned"] = 0.0
        state["positions"] = {}
        state["history"] = []
        state["wins"] = 0
        state["losses"] = 0
        save_state(state)
        st.rerun()

    if state["positions"]:
        st.subheader("📊 Активные позиции в раунде")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал мейкер-ордеров и выплат")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:50])), use_container_width=True)

    if state["running"]:
        cfg = {
            "round_limit": round_limit,
            "max_entry": max_entry,
            "hedge_ratio": hedge_ratio
        }
        run_maker_tick(market, cfg)
        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("🧬 Авто-калибратор по публичным сделкам кошелька Polymarket")
    wallet_addr = st.text_input("Адрес кошелька-оригинала (0x...)", value=DEFAULT_WATCH_WALLET)
    if st.button("🔍 Выгрузить сделки и калибровать бота", use_container_width=True):
        try:
            r = requests.get(f"{DATA_BASE}/trades", params={"user": wallet_addr.lower(), "limit": 200}, timeout=6)
            if r.status_code == 200:
                trades = r.json()
                if trades and isinstance(trades, list):
                    df_t = pd.DataFrame(trades)
                    st.success(f"Загружено {len(df_t)} последних сделок кошелька!")
                    if "size" in df_t.columns and "price" in df_t.columns:
                        df_t["size"] = pd.to_numeric(df_t["size"], errors="coerce")
                        df_t["price"] = pd.to_numeric(df_t["price"], errors="coerce")
                        df_t["usdc_val"] = (df_t["size"] * df_t["price"]).round(2)
                        valid = df_t.dropna(subset=["usdc_val", "price"])
                        valid = valid[valid["usdc_val"] >= 2.0]
                        if not valid.empty:
                            p25 = float(np.percentile(valid["usdc_val"], 25))
                            p75 = float(np.percentile(valid["usdc_val"], 75))
                            med_price = float(valid["price"].median())
                            state["calibrated_lot_min"] = max(8.0, round(p25, 0))
                            state["calibrated_lot_max"] = max(15.0, round(p75, 0))
                            state["calibrated_max_price"] = min(0.85, max(0.68, round(med_price + 0.14, 2)))
                            save_state(state)
                            st.info(f"Параметры применены: лот **${state['calibrated_lot_min']:.0f}–${state['calibrated_lot_max']:.0f}**, потолок цены **{state['calibrated_max_price']}**")
                    cols = [c for c in ["timestamp", "title", "outcome", "side", "price", "size", "usdc_val"] if c in df_t.columns]
                    st.dataframe(safe_df(df_t[cols].head(40)), use_container_width=True)
                else:
                    st.warning("Сделки по этому адресу не найдены или API вернул пустой список.")
            else:
                st.error(f"Ошибка Data API: код {r.status_code}")
        except Exception as e:
            st.error(f"Ошибка запроса: {e}")
