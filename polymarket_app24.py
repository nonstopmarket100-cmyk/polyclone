import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v24)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v24.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_BASE = "https://data-api.polymarket.com"
COINBASE_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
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
                data.setdefault("closed_pnl", 0.0)
                data.setdefault("rebates_earned", 0.0)
                data.setdefault("wins", 0)
                data.setdefault("losses", 0)
                data.setdefault("skips", 0)
                data.setdefault("lot_choices", [14, 18, 24, 32, 40])
                data.setdefault("max_entry", 0.80)
                return data
        except Exception:
            pass
    return {
        "balance": 5000.0,
        "start_balance": 5000.0,
        "closed_pnl": 0.0,
        "rebates_earned": 0.0,
        "wins": 0,
        "losses": 0,
        "skips": 0,
        "lot_choices": [14, 18, 24, 32, 40],
        "max_entry": 0.80,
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

st.title("₿ Polyclone: Мейкер-движок BTC 5m (v24 Активный)")

tab1, tab2 = st.tabs(["⚡ Торговый движок (v24)", "🧬 Авто-формула кошелька (Data API)"])

def get_coinbase_btc_feed():
    try:
        r = requests.get(
            COINBASE_CANDLES,
            params={"granularity": 60},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=2
        )
        if r.status_code == 200:
            candles = r.json()
            if isinstance(candles, list) and len(candles) >= 3:
                c0 = candles[0]
                c1 = candles[1]
                curr = float(c0[4])
                open_1m = float(c0[3])
                open_2m = float(c1[3])
                return curr, round(curr - open_1m, 2), round(curr - open_2m, 2)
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
            bids = [float(b["price"]) for b in book.get("bids", []) if 0.05 <= float(b["price"]) <= 0.98]
            asks = [float(a["price"]) for a in book.get("asks", []) if 0.05 <= float(a["price"]) <= 0.99]
            best_bid = max(bids) if bids else max(0.05, round(fallback_price - 0.01, 3))
            best_ask = min(asks) if asks else min(0.99, round(fallback_price + 0.01, 3))
            maker_price = round(best_bid + 0.01, 3) if (best_ask - best_bid) >= 0.02 else round(best_bid, 3)
            return maker_price, best_bid, best_ask
    except Exception:
        pass
    p = round(max(0.05, min(0.98, fallback_price - 0.005)), 3)
    return p, p, round(min(0.99, p + 0.01), 3)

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
        return round_limit * 0.35, "Фаза 1: Старт (35%)"
    elif elapsed <= 210:
        return round_limit * 0.80, "Фаза 2: Набор (80%)"
    else:
        return round_limit * 1.00, "Фаза 3: Финиш (100%)"

def run_tick(round_limit, hedge_ratio, max_entry_price, btc_min_move):
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")
    btc_price, delta_1m, delta_2m = get_coinbase_btc_feed()
    btc_ok = btc_price is not None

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
            state["closed_pnl"] += pnl
            if pnl >= 0:
                state["wins"] += 1
            else:
                state["losses"] += 1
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

    markets = get_live_btc_5m_markets()
    if not markets:
        return markets, btc_price, delta_1m, delta_2m

    target = markets[0]
    m_id = target["id"]
    sec_left = target["sec_left"]

    if sec_left <= 12 or sec_left > 296:
        return markets, btc_price, delta_1m, delta_2m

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
    if rem_limit < 8.0 or state["balance"] < 8.0:
        return markets, btc_price, delta_1m, delta_2m

    side = None
    price = 0.0
    phase = "MAKER_PUSH"
    lots = state.get("lot_choices", [14, 18, 24, 32, 40])

    # 1. Парный старт в первые 90 секунд
    if pos["up_shares"] == 0 and sec_left > 210 and 0.15 <= up_m <= 0.65:
        side, price, phase = "Up", up_m, "MAKER_START"
    elif pos["down_shares"] == 0 and sec_left > 210 and 0.15 <= down_m <= 0.65:
        side, price, phase = "Down", down_m, "MAKER_START"
    else:
        total = pos["up_shares"] + pos["down_shares"]
        ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0.5
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_price = up_m if min_side == "Up" else down_m

        # 2. Дешевый мейкер-хедж на откатах (до <= 0.28)
        if total > 0 and ratio < hedge_ratio and 0.08 <= min_price <= 0.28:
            side, price, phase = min_side, min_price, "MAKER_HEDGE"
        # 3. Набор лидера до последних 55 секунд с мягким порогом импульса Coinbase ($1.50)
        elif sec_left > 55:
            cand_side = "Up" if up_m >= down_m else "Down"
            cand_price = up_m if cand_side == "Up" else down_m

            if 0.51 <= cand_price <= max_entry_price:
                if not btc_ok:
                    side, price, phase = cand_side, cand_price, "MAKER_PUSH"
                elif cand_side == "Up" and delta_1m >= btc_min_move and delta_2m >= -2.0:
                    side, price, phase = "Up", up_m, "MAKER_PUSH"
                elif cand_side == "Down" and delta_1m <= -btc_min_move and delta_2m <= 2.0:
                    side, price, phase = "Down", down_m, "MAKER_PUSH"
                else:
                    state["skips"] += 1
                    return markets, btc_price, delta_1m, delta_2m

    if not side or price <= 0.05:
        return markets, btc_price, delta_1m, delta_2m

    if phase in ["MAKER_START", "MAKER_HEDGE"]:
        raw_usdc = float(random.choice(lots[:3]))
    else:
        raw_usdc = float(random.choice(lots[2:])) if price <= 0.68 else float(random.choice(lots[:3]))

    actual_usdc = min(raw_usdc, rem_limit, state["balance"])
    if actual_usdc < 5.0:
        return markets, btc_price, delta_1m, delta_2m

    shares = round(actual_usdc / price, 2)
    rebate = round(actual_usdc * 0.0025, 3)

    state["balance"] = state["balance"] - actual_usdc + rebate
    state["rebates_earned"] += rebate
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
        "rebate": rebate,
        "pnl": 0.0,
        "btc_1m": delta_1m
    })
    return markets, btc_price, delta_1m, delta_2m

with tab1:
    c1, c2, c3, c4, c5 = st.columns(5)
    round_limit = c1.number_input("Лимит на раунд ($)", 50.0, 5000.0, 250.0, step=25.0)
    tick_sec = c2.number_input("Интервал тика (сек)", 3, 20, 6)
    hedge_ratio = c3.slider("Порог хеджа", 0.10, 0.45, 0.25)
    max_entry_price = c4.slider("Макс. цена входа", 0.65, 0.90, float(state.get("max_entry", 0.80)))
    btc_min_move = c5.number_input("Мин. импульс BTC ($)", 0.5, 15.0, 1.5, step=0.5)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить v24", use_container_width=True):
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
        state["rebates_earned"] = 0.0
        state["wins"] = 0
        state["losses"] = 0
        state["skips"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    if state["running"]:
        markets, btc_price, delta_1m, delta_2m = run_tick(round_limit, hedge_ratio, max_entry_price, btc_min_move)
        save_state(state)
    else:
        markets = get_live_btc_5m_markets()
        btc_price, delta_1m, delta_2m = get_coinbase_btc_feed()

    start_bal = state.get("start_balance", 5000.0)
    closed_pnl = state.get("closed_pnl", 0.0)
    rebates = state.get("rebates_earned", 0.0)
    dist_bank = start_bal + closed_pnl + rebates
    in_work = sum(p.get("spent", 0.0) for p in state["positions"].values())

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("💰 Итоговый банк (закрытые + rew)", f"${dist_bank:,.2f}", f"{closed_pnl + rebates:+.2f}$ (rew +{rebates:.2f}$)")
    m2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"В раунде: ${in_work:,.2f}")
    m3.metric("📊 Раунды (+ / -)", f"{state.get('wins', 0)}W / {state.get('losses', 0)}L", f"Фильтр: {state.get('skips', 0)} проп.")
    if btc_price:
        m4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.2f}", f"1m: {delta_1m:+.2f}$ | 2m: {delta_2m:+.2f}$")
    else:
        m4.metric("₿ Coinbase BTC/USD", "Резерв CLOB", "Авторежим")

    if markets:
        sec_left = max(0, int(markets[0]["sec_left"]))
        mins, secs = divmod(sec_left, 60)
        cap_now, phase_name = get_phase_cap(sec_left, round_limit)
        st.subheader(f"⏱ Таймер раунда: {mins:02d}:{secs:02d} — {markets[0]['question']} | {phase_name} (${cap_now:.0f})")
        st.progress(min(1.0, max(0.0, (300 - sec_left) / 300.0)))
    else:
        st.warning("Ожидание нового 5-минутного окна BTC...")

    if state["positions"]:
        st.subheader("📊 Позиции в работе")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал ордеров, ребейтов и выплат")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

    if state["running"]:
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("🧬 Автоматический разбор формулы кошелька Polymarket")
    wallet_addr = st.text_input("Адрес кошелька (0x...)", value=DEFAULT_TARGET_WALLET)
    if st.button("🔍 Выгрузить сделки и калибровать бота", use_container_width=True):
        try:
            r = requests.get(f"{DATA_BASE}/trades", params={"user": wallet_addr.strip(), "limit": 200}, timeout=6)
            if r.status_code == 200:
                trades = r.json()
                if isinstance(trades, list) and len(trades) > 0:
                    df_t = pd.DataFrame(trades)
                    df_t["size"] = pd.to_numeric(df_t.get("size", 0), errors="coerce").fillna(0)
                    df_t["price"] = pd.to_numeric(df_t.get("price", 0), errors="coerce").fillna(0)
                    df_t["usdc"] = (df_t["size"] * df_t["price"]).round(2)
                    valid = df_t[(df_t["usdc"] >= 2.0) & (df_t["price"] > 0.05) & (df_t["price"] < 0.99)]

                    if not valid.empty:
                        q20, q40, q60, q80, q90 = np.quantile(valid["usdc"], [0.20, 0.40, 0.60, 0.80, 0.90])
                        new_lots = sorted(list(set([max(5, int(round(x))) for x in [q20, q40, q60, q80, q90]])))
                        if len(new_lots) < 3:
                            new_lots = [12, 18, 25, 33, 42]
                        p_max = round(min(0.84, max(0.72, float(np.quantile(valid["price"], 0.85)))), 2)

                        state["lot_choices"] = new_lots
                        state["max_entry"] = p_max
                        save_state(state)

                        st.success(f"Калибровка выполнена! Диапазон лотов: {new_lots} $, макс. цена входа: {p_max}")
                        st.dataframe(safe_df(valid[["timestamp", "side", "price", "size", "usdc"]].head(30)), use_container_width=True)
                else:
                    st.warning("Сделки по адресу не найдены.")
            else:
                st.error(f"Ошибка Data API: статус {r.status_code}")
        except Exception as e:
            st.error(f"Ошибка подключения: {e}")
