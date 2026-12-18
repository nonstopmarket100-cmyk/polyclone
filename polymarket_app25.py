import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v25)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v25.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
COINBASE_BASE = "https://api.exchange.coinbase.com"
DATA_API_BASE = "https://data-api.polymarket.com"
DEFAULT_TARGET_WALLET = "0x71a70f24538d885d1b45f9cea158a2cdf2e56fcf"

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
                data.setdefault("rebates_earned", 0.0)
                data.setdefault("wins", 0)
                data.setdefault("losses", 0)
                data.setdefault("lot_min", 14.0)
                data.setdefault("lot_max", 42.0)
                data.setdefault("max_entry", 0.80)
                data.setdefault("target_wallet", DEFAULT_TARGET_WALLET)
                return data
        except Exception:
            pass
    return {
        "balance": 5000.0,
        "start_balance": 5000.0,
        "rebates_earned": 0.0,
        "wins": 0,
        "losses": 0,
        "lot_min": 14.0,
        "lot_max": 42.0,
        "max_entry": 0.80,
        "target_wallet": DEFAULT_TARGET_WALLET,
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
            if isinstance(candles, list) and len(candles) >= 2:
                # Coinbase format: [time, low, high, open, close, volume]
                c0 = candles[0]
                c1 = candles[1]
                cur_price = float(c0[4])
                open_1m = float(c0[3])
                open_2m = float(c1[3])
                delta_1m = round(cur_price - open_1m, 2)
                delta_2m = round(cur_price - open_2m, 2)
                return cur_price, delta_1m, delta_2m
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
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2)
        if r.status_code == 200:
            book = r.json()
            bids = [float(b["price"]) for b in book.get("bids", []) if 0.03 <= float(b["price"]) <= 0.98]
            asks = [float(a["price"]) for a in book.get("asks", []) if 0.04 <= float(a["price"]) <= 0.99]
            best_bid = max(bids) if bids else max(0.03, round(fallback_price - 0.01, 3))
            best_ask = min(asks) if asks else min(0.99, round(fallback_price + 0.01, 3))
            if best_ask - best_bid >= 0.02:
                maker_price = round(best_bid + 0.01, 3)
            else:
                maker_price = round(best_bid, 3)
            return maker_price, best_bid, best_ask
    except Exception:
        pass
    p = round(max(0.04, min(0.98, fallback_price)), 3)
    return p, round(max(0.03, p - 0.01), 3), round(min(0.99, p + 0.01), 3)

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

def analyze_target_wallet(wallet_addr):
    try:
        r = requests.get(
            f"{DATA_API_BASE}/trades",
            params={"user": wallet_addr.strip(), "limit": 150},
            timeout=5
        )
        if r.status_code == 200:
            trades = r.json()
            if isinstance(trades, list) and trades:
                df = pd.DataFrame(trades)
                usdc_vals = []
                prices = []
                for _, row in df.iterrows():
                    sz = float(row.get("size", 0) or 0)
                    pr = float(row.get("price", 0) or 0)
                    if sz > 0 and 0.01 <= pr <= 0.99:
                        usdc_vals.append(sz * pr)
                        prices.append(pr)
                if usdc_vals:
                    s_u = pd.Series(usdc_vals)
                    s_p = pd.Series(prices)
                    p25 = round(float(np.percentile(s_u, 25)), 1)
                    p75 = round(float(np.percentile(s_u, 75)), 1)
                    p85_price = round(float(np.percentile(s_p, 85)), 2)
                    return {
                        "count": len(usdc_vals),
                        "lot_min": max(8.0, min(p25, 35.0)),
                        "lot_max": max(20.0, min(p75, 80.0)),
                        "max_entry": max(0.72, min(p85_price, 0.84)),
                        "median_lot": round(float(s_u.median()), 2),
                        "df": df.head(40)
                    }
    except Exception:
        pass
    return None

def get_phase_cap(sec_left, total_limit):
    elapsed = 300 - sec_left
    if elapsed <= 90:
        return round(total_limit * 0.35, 2), "Фаза 1: Старт (35%)"
    elif elapsed <= 210:
        return round(total_limit * 0.80, 2), "Фаза 2: Разгон (80%)"
    else:
        return round(total_limit * 1.00, 2), "Фаза 3: Финиш (100%)"

def calc_maker_lot(phase, lot_min, lot_max):
    low = int(max(5, round(lot_min)))
    high = int(max(low + 2, round(lot_max)))
    if phase == "MAKER_START":
        return float(random.randint(low, max(low + 3, int((low + high) * 0.55))))
    elif phase == "MAKER_HEDGE":
        return float(random.randint(low, max(low + 4, int((low + high) * 0.65))))
    else:
        return float(random.randint(int((low + high) * 0.45), high))

def run_bot_tick(state, round_limit, hedge_ratio, max_entry_price, against_btc_limit):
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")
    btc_price, delta_1m, delta_2m = get_coinbase_btc_pulse()
    markets = get_live_btc_5m_markets()

    # 1. Клиринг завершенных раундов (через 37 сек после окончания)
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
                "market": pos["question"][:30],
                "action": f"REDEEM ({real_win})",
                "usdc": round(payout, 2),
                "price": 1.0,
                "rebate": 0.0,
                "pnl": round(pnl, 2),
                "btc_1m": delta_1m
            })
            del state["positions"][pid]

    # 2. Торговый цикл по текущему 5-минутному окну BTC
    if markets:
        target = markets[0]
        m_id = target["id"]
        sec_left = target["sec_left"]

        if sec_left > 25:
            tokens = target["tokens"]
            up_m, up_bid, up_ask = get_maker_quote(tokens[0], target["prices"][0]) if len(tokens) > 0 else (target["prices"][0], target["prices"][0], target["prices"][0])
            down_m, down_bid, down_ask = get_maker_quote(tokens[1], target["prices"][1]) if len(tokens) > 1 else (target["prices"][1], target["prices"][1], target["prices"][1])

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
            rem_limit = phase_cap - pos["spent"]

            side = None
            price = 0.0
            phase = None

            # Парный старт в первые 75 сек (sec_left > 225)
            if pos["up_shares"] == 0 and sec_left > 225 and 0.15 <= up_m <= 0.72:
                side, price, phase = "Up", up_m, "MAKER_START"
            elif pos["down_shares"] == 0 and sec_left > 225 and 0.15 <= down_m <= 0.72:
                side, price, phase = "Down", down_m, "MAKER_START"
            else:
                total = pos["up_shares"] + pos["down_shares"]
                ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0.0
                min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
                min_price = up_m if min_side == "Up" else down_m

                # Дешевый хедж при перекосе позиции и цене аутсайдера <= 0.28
                if total > 0 and ratio < hedge_ratio and 0.06 <= min_price <= 0.28:
                    side, price, phase = min_side, min_price, "MAKER_HEDGE"
                # Набор лидера до последних 35 сек: приоритет у стакана, Coinbase работает как тормоз против резких разворотов
                elif sec_left > 35:
                    if up_m >= down_m and 0.51 <= up_m <= max_entry_price:
                        if delta_1m >= -against_btc_limit:
                            side, price, phase = "Up", up_m, "MAKER_PUSH"
                    elif down_m > up_m and 0.51 <= down_m <= max_entry_price:
                        if delta_1m <= against_btc_limit:
                            side, price, phase = "Down", down_m, "MAKER_PUSH"

            if side and rem_limit >= 8.0 and state["balance"] >= 8.0:
                raw_lot = calc_maker_lot(phase, state.get("lot_min", 14.0), state.get("lot_max", 42.0))
                actual_usdc = round(min(raw_lot, rem_limit, state["balance"]), 2)
                if actual_usdc >= 8.0 and 0.04 <= price <= 0.96:
                    shares = round(actual_usdc / price, 2)
                    rebate = round(actual_usdc * 0.0025, 3)
                    state["balance"] = round(state["balance"] - actual_usdc + rebate, 4)
                    state["rebates_earned"] = round(state.get("rebates_earned", 0.0) + rebate, 4)
                    pos["spent"] = round(pos["spent"] + actual_usdc, 2)
                    if side == "Up":
                        pos["up_shares"] = round(pos["up_shares"] + shares, 2)
                    else:
                        pos["down_shares"] = round(pos["down_shares"] + shares, 2)

                    state["history"].insert(0, {
                        "time": now_str,
                        "market": target["question"][:30],
                        "action": f"{phase} {side}",
                        "usdc": actual_usdc,
                        "price": price,
                        "rebate": rebate,
                        "pnl": 0.0,
                        "btc_1m": delta_1m
                    })

    return markets, btc_price, delta_1m, delta_2m

st.title("₿ Polyclone: Мейкер BTC 5m + Coinbase (v25)")

tab1, tab2 = st.tabs(["⚡ Мейкер-движок BTC 5m", "🧬 Авто-формула кошелька"])

with tab1:
    c1, c2, c3, c4, c5 = st.columns(5)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 50.0, 5000.0, 250.0, step=25.0)
    tick_sec = c2.number_input("Интервал тика (сек)", 3, 20, 6)
    hedge_ratio = c3.slider("Порог хеджа", 0.10, 0.45, 0.25)
    max_entry_price = c4.slider("Макс. цена входа", 0.65, 0.88, float(state.get("max_entry", 0.80)))
    against_btc_limit = c5.number_input("Тормоз против BTC ($)", 2.0, 30.0, 6.0, step=1.0)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить v25", use_container_width=True):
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
        state["rebates_earned"] = 0.0
        state["wins"] = 0
        state["losses"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    if state["running"]:
        markets, btc_price, delta_1m, delta_2m = run_bot_tick(
            state, round_limit, hedge_ratio, max_entry_price, against_btc_limit
        )
        save_state(state)
    else:
        markets = get_live_btc_5m_markets()
        btc_price, delta_1m, delta_2m = get_coinbase_btc_pulse()

    in_work = sum(p.get("spent", 0.0) for p in state["positions"].values())
    closed_equity = state["balance"] + in_work
    start_bal = state.get("start_balance", 5000.0)
    net_closed_pnl = closed_equity - start_bal

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("💰 Банк (после закрытых)", f"${closed_equity:,.2f}", f"{net_closed_pnl:+.2f}$")
    m2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"В работе: ${in_work:.0f}")
    m3.metric("🎁 Мейкер Rewards", f"+${state.get('rebates_earned', 0.0):.2f}", "0% комиссия")
    m4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.2f}" if btc_price else "Ожидание...", f"1m: {delta_1m:+.2f}$")
    m5.metric("📊 Раунды (+ / -)", f"{state.get('wins', 0)}W / {state.get('losses', 0)}L", "🟢 РАБОТАЕТ" if state["running"] else "🔴 СТОП")

    if markets:
        cur = markets[0]
        sec_left = int(cur["sec_left"])
        mins, secs = divmod(max(0, sec_left), 60)
        phase_cap, phase_name = get_phase_cap(sec_left, round_limit)
        st.subheader(f"⏱ Таймер раунда: {mins:02d}:{secs:02d} — {cur['question']} | {phase_name} (${phase_cap:.0f})")
        st.progress(min(1.0, max(0.0, (300 - sec_left) / 300.0)))

        df_m = pd.DataFrame(markets)[["question", "prices", "sec_left"]]
        df_m.columns = ["Рынок", "Цены [Up, Down]", "Осталось сек"]
        st.dataframe(safe_df(df_m), use_container_width=True)
    else:
        st.warning("Ожидание нового 5-минутного окна BTC...")

    if state["positions"]:
        st.subheader("📊 Позиции в работе")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал ордеров, ребейтов и выплат")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:80])), use_container_width=True)

    if state["running"]:
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("Автоматическая калибровка по кошельку-оригиналу (Polymarket Data API)")
    wallet_in = st.text_input("Адрес кошелька Polymarket (0x...)", value=state.get("target_wallet", DEFAULT_TARGET_WALLET))
    if st.button("🔍 Выгрузить сделки и калибровать бота", use_container_width=True):
        res = analyze_target_wallet(wallet_in)
        if res:
            state["target_wallet"] = wallet_in
            state["lot_min"] = res["lot_min"]
            state["lot_max"] = res["lot_max"]
            state["max_entry"] = res["max_entry"]
            save_state(state)
            st.success(f"Проанализировано {res['count']} сделок! Лоты: ${res['lot_min']:.0f}–${res['lot_max']:.0f}, макс. вход: {res['max_entry']}")
            st.dataframe(safe_df(res["df"]), use_container_width=True)
        else:
            st.error("Не удалось получить сделки по этому адресу. Проверь формат 0x... или повтори через пару секунд.")
