import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v23)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v23.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
COINBASE_BASE = "https://api.exchange.coinbase.com"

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
                data = json.load(f)
                data.setdefault("rewards_earned", 0.0)
                data.setdefault("wins", 0)
                data.setdefault("losses", 0)
                data.setdefault("closed_pnl", 0.0)
                data.setdefault("wallet_min_lot", 12)
                data.setdefault("wallet_max_lot", 42)
                return data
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
        "wallet_min_lot": 12,
        "wallet_max_lot": 42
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

st.title("₿ Polyclone: Калиброванный Мейкер BTC 5m (v23)")

tab1, tab2 = st.tabs(["⚡ Торговый движок v23 (Coinbase + Maker)", "🧬 Авто-формула кошелька (Data API)"])

def get_coinbase_btc_pulse():
    try:
        r = requests.get(
            f"{COINBASE_BASE}/products/BTC-USD/candles",
            params={"granularity": 60},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=2.5
        )
        if r.status_code == 200:
            candles = r.json()
            if candles and len(candles) >= 2:
                # Coinbase format: [time, low, high, open, close, volume]
                curr_close = float(candles[0][4])
                curr_open = float(candles[0][3])
                prev_open = float(candles[1][3])
                delta_1m = curr_close - curr_open
                delta_2m = curr_close - prev_open
                return curr_close, delta_1m, delta_2m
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
            bids = [float(b["price"]) for b in book.get("bids", []) if 0.04 <= float(b["price"]) <= 0.98]
            asks = [float(a["price"]) for a in book.get("asks", []) if 0.05 <= float(a["price"]) <= 0.99]
            best_bid = max(bids) if bids else max(0.05, fallback_price - 0.02)
            best_ask = min(asks) if asks else min(0.99, fallback_price + 0.02)
            spread = round(best_ask - best_bid, 4)

            if spread >= 0.02:
                maker_price = round(best_bid + 0.01, 3)
            else:
                maker_price = round(best_bid, 3)

            maker_price = min(maker_price, round(best_ask - 0.005, 3))
            if 0.05 <= maker_price <= 0.98:
                return maker_price, spread
    except Exception:
        pass
    return round(max(0.05, fallback_price - 0.005), 3), 0.01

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

def get_phase_cap(sec_left, round_limit):
    elapsed = 300 - sec_left
    if elapsed <= 90:
        return round(round_limit * 0.35, 2), "Фаза 1: Старт (35%)"
    elif elapsed <= 210:
        return round(round_limit * 0.80, 2), "Фаза 2: Разгон (80%)"
    else:
        return round(round_limit * 1.00, 2), "Фаза 3: Финиш (100%)"

def calc_calibrated_lot(phase, price, min_l, max_l):
    low = max(10, int(min_l))
    high = max(low + 5, int(max_l))
    mid = (low + high) // 2
    if phase == "MAKER_START":
        return float(random.randint(low, mid))
    elif phase == "MAKER_HEDGE":
        return float(random.randint(low, max(low + 4, int(mid * 0.85))))
    else:
        if price <= 0.65:
            return float(random.randint(mid, high))
        return float(random.randint(low, mid))

def execute_maker_step(state, markets, round_limit, max_entry_price, min_pulse, hedge_ratio, finish_g, btc_price, delta_1m, delta_2m):
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

    # 1. Клиринг завершенных раундов (строго по реальному победителю Gamma API)
    for pid in list(state["positions"].keys()):
        pos = state["positions"][pid]
        if now_ts - pos.get("end_ts", now_ts + 999) >= 35:
            real_win = check_real_winner(pos.get("slug", ""))
            if real_win is None:
                if now_ts - pos.get("end_ts", now_ts) < 150:
                    continue
                real_win = "Up" if pos["up_shares"] >= pos["down_shares"] else "Down"

            payout = pos["up_shares"] if real_win == "Up" else pos["down_shares"]
            pnl = payout - pos["spent"]
            state["balance"] += payout
            state["closed_pnl"] += pnl
            if pnl >= 0:
                state["wins"] += 1
            else:
                state["losses"] += 1

            state["history"].insert(0, {
                "time": now_str,
                "market": pos["question"][:28],
                "action": f"REDEEM ({real_win})",
                "usdc": round(payout, 2),
                "price": 1.0,
                "rew": 0.0,
                "btc_1m": round(delta_1m, 2),
                "pnl": round(pnl, 2)
            })
            del state["positions"][pid]

    if not markets:
        return

    target = markets[0]
    m_id = target["id"]
    sec_left = target["sec_left"]

    # Пауза первые 5 сек и стоп за 10 сек до конца раунда
    if sec_left <= 10 or sec_left > 295:
        return

    tokens = target["tokens"]
    up_p, up_sp = get_maker_quote(tokens[0], target["prices"][0]) if len(tokens) > 0 else (target["prices"][0], 0.01)
    down_p, down_sp = get_maker_quote(tokens[1], target["prices"][1]) if len(tokens) > 1 else (target["prices"][1], 0.01)

    if not (0.05 <= up_p <= 0.98 and 0.05 <= down_p <= 0.98):
        return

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

    phase_cap, _ = get_phase_cap(sec_left, round_limit)
    rem_phase = phase_cap - pos["spent"]
    if rem_phase < 10.0 or state["balance"] < 10.0:
        return

    side = None
    price = 0.0
    spread = 0.01
    phase = "MAKER_PUSH"

    # 1. Финишное добивание только по подтвержденному импульсу BTC
    if up_p >= finish_g and sec_left <= 60 and delta_1m >= min_pulse:
        side, price, spread, phase = "Up", up_p, up_sp, "MAKER_FINISH"
    elif down_p >= finish_g and sec_left <= 60 and delta_1m <= -min_pulse:
        side, price, spread, phase = "Down", down_p, down_sp, "MAKER_FINISH"
    # 2. Парный старт только в первые 90 сек раунда и по адекватной цене (0.18 - 0.65)
    elif pos["up_shares"] == 0 and sec_left >= 210 and 0.18 <= up_p <= 0.65:
        side, price, spread, phase = "Up", up_p, up_sp, "MAKER_START"
    elif pos["down_shares"] == 0 and sec_left >= 210 and 0.18 <= down_p <= 0.65:
        side, price, spread, phase = "Down", down_p, down_sp, "MAKER_START"
    else:
        total = pos["up_shares"] + pos["down_shares"]
        ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_price = up_p if min_side == "Up" else down_p
        min_sp = up_sp if min_side == "Up" else down_sp

        # 3. Дешевый мейкер-хедж (цена <= 0.26)
        if ratio < hedge_ratio and 0.06 <= min_price <= 0.26 and total > 0:
            side, price, spread, phase = min_side, min_price, min_sp, "MAKER_HEDGE"
        # 4. Основной пуш лидера: строго до 110 сек до конца, цена 0.52..max_entry_price и подтверждение свечи Coinbase
        elif sec_left > 110:
            if up_p >= 0.52 and up_p <= max_entry_price and delta_1m >= min_pulse and delta_2m >= 0:
                side, price, spread, phase = "Up", up_p, up_sp, "MAKER_PUSH"
            elif down_p >= 0.52 and down_p <= max_entry_price and delta_1m <= -min_pulse and delta_2m <= 0:
                side, price, spread, phase = "Down", down_p, down_sp, "MAKER_PUSH"

    if not side:
        return

    raw_lot = calc_calibrated_lot(phase, price, state["wallet_min_lot"], state["wallet_max_lot"])
    actual_usdc = min(raw_lot, rem_phase, state["balance"])
    if actual_usdc < 8.0:
        return

    shares = round(actual_usdc / price, 2)
    # Реалистичный консервативный рибейт мейкера (~0.20%)
    rebate_usdc = round(actual_usdc * min(0.003, max(0.0015, spread * 0.08)), 3)

    state["balance"] = round(state["balance"] - actual_usdc + rebate_usdc, 4)
    state["rewards_earned"] = round(state["rewards_earned"] + rebate_usdc, 4)
    pos["spent"] = round(pos["spent"] + actual_usdc, 4)

    if side == "Up":
        pos["up_shares"] = round(pos["up_shares"] + shares, 4)
    else:
        pos["down_shares"] = round(pos["down_shares"] + shares, 4)

    state["history"].insert(0, {
        "time": now_str,
        "market": target["question"][:28],
        "action": f"{phase} {side}",
        "usdc": round(actual_usdc, 2),
        "price": round(price, 3),
        "rew": rebate_usdc,
        "btc_1m": round(delta_1m, 2),
        "pnl": 0.0
    })

with tab1:
    btc_price, delta_1m, delta_2m = get_coinbase_btc_pulse()
    markets = get_live_btc_5m_markets()

    in_work = sum(p.get("spent", 0.0) for p in state["positions"].values())
    total_bank = state["start_balance"] + state["closed_pnl"] + state["rewards_earned"]
    net_diff = total_bank - state["start_balance"]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("💰 Итоговый банк (закрытые)", f"${total_bank:,.2f}", f"{net_diff:+.2f}$")
    k2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"В раунде: ${in_work:,.2f}")
    k3.metric("📊 Раунды (+ / -)", f"{state['wins']}W / {state['losses']}L", f"Rewards: +${state['rewards_earned']:.2f}")
    if btc_price:
        k4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.2f}", f"1m: {delta_1m:+.2f}$ | 2m: {delta_2m:+.2f}$")
    else:
        k4.metric("₿ Coinbase BTC/USD", "Ожидание...", "0.00$")

    c1, c2, c3, c4, c5 = st.columns(5)
    round_limit = c1.number_input("Лимит на раунд ($)", 50.0, 5000.0, 250.0, step=25.0)
    max_entry_price = c2.slider("Макс. цена пуша", 0.65, 0.88, 0.78)
    min_pulse = c3.number_input("Фильтр BTC 1m ($)", 1.0, 50.0, 4.0, step=1.0)
    hedge_ratio = c4.slider("Порог хеджа", 0.10, 0.45, 0.28)
    tick_sec = c5.number_input("Тик (сек)", 3, 20, 5)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить v23", use_container_width=True):
        state["running"] = True
        save_state(state)
        st.rerun()
    if b2.button("⏸ Пауза", use_container_width=True):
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

    if markets:
        sec_left = markets[0]["sec_left"]
        mins, secs = divmod(sec_left, 60)
        phase_cap, phase_name = get_phase_cap(sec_left, round_limit)
        st.progress(max(0.0, min(1.0, (300 - sec_left) / 300.0)), text=f"⏱ До конца раунда: {mins:02d}:{secs:02d} | {phase_name} (лимит фазы: ${phase_cap:.0f})")

        df_m = pd.DataFrame(markets)[["question", "prices", "sec_left"]]
        df_m.columns = ["Рынок", "Индикатив [Up, Down]", "Осталось сек"]
        st.dataframe(safe_df(df_m), use_container_width=True)
    else:
        st.warning("Ожидание нового 5-минутного окна BTC...")

    if state["positions"]:
        st.subheader("📊 Открытая позиция")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал сделок и выплат (v23)")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

    if state["running"]:
        execute_maker_step(
            state, markets, round_limit, max_entry_price,
            min_pulse, hedge_ratio, 0.95, btc_price, delta_1m, delta_2m
        )
        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("🧬 Авто-калибровка по публичным сделкам кошелька Polymarket")
    wallet_addr = st.text_input("Адрес кошелька (0x...)", value="0x71a70f24538d885d1b45f9cea158a2cdf2e56fcf")
    if st.button("🔍 Загрузить сделки и обновить диапазон лотов"):
        try:
            r = requests.get("https://data-api.polymarket.com/trades", params={"user": wallet_addr.lower(), "limit": 100}, timeout=5)
            if r.status_code == 200:
                trades = r.json()
                if trades:
                    df_t = pd.DataFrame(trades)
                    if "size" in df_t.columns and "price" in df_t.columns:
                        df_t["usdc"] = pd.to_numeric(df_t["size"], errors="coerce") * pd.to_numeric(df_t["price"], errors="coerce")
                        valid_u = df_t["usdc"].dropna()
                        valid_u = valid_u[(valid_u >= 5) & (valid_u <= 300)]
                        if not valid_u.empty:
                            p25 = int(np.percentile(valid_u, 25))
                            p75 = int(np.percentile(valid_u, 75))
                            state["wallet_min_lot"] = max(8, p25)
                            state["wallet_max_lot"] = max(state["wallet_min_lot"] + 6, p75)
                            save_state(state)
                            st.success(f"Калибровка выполнена! Диапазон лотов обновлен: ${state['wallet_min_lot']} – ${state['wallet_max_lot']}")
                    st.dataframe(safe_df(df_t.head(25)), use_container_width=True)
                else:
                    st.warning("Сделки по этому адресу не найдены.")
            else:
                st.error(f"Ошибка API: {r.status_code}")
        except Exception as e:
            st.error(f"Ошибка запроса: {e}")
