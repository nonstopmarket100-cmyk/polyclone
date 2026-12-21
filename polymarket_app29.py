import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone Active Original (v29)", page_icon="⚡", layout="wide")

STATE_FILE = "bot_state_v29.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_API = "https://data-api.polymarket.com"
COINBASE_BASE = "https://api.exchange.coinbase.com"
TARGET_WALLET = "0x71a70f24538d885d1b45f9cea158a2cdf2e56fcf"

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
                data.setdefault("wins", 0)
                data.setdefault("losses", 0)
                data.setdefault("orders_sent", 0)
                data.setdefault("orders_filled", 0)
                data.setdefault("lot_min", 14.0)
                data.setdefault("lot_max", 45.0)
                return data
        except Exception:
            pass
    return {
        "balance": 5000.0,
        "start_balance": 5000.0,
        "closed_pnl": 0.0,
        "wins": 0,
        "losses": 0,
        "orders_sent": 0,
        "orders_filled": 0,
        "lot_min": 14.0,
        "lot_max": 45.0,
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

st.title("⚡ Polyclone v29 — Активный алгоритм оригинала + 5 защит аудита")

tab1, tab2 = st.tabs([
    "📡 Живой симулятор (Активный старт с 1-й сек)",
    "🧬 Калибровка лотов по кошельку"
])

def get_coinbase_btc_pulse():
    try:
        r = requests.get(
            f"{COINBASE_BASE}/products/BTC-USD/candles",
            params={"granularity": 60},
            timeout=3
        )
        if r.status_code == 200:
            candles = r.json()
            if isinstance(candles, list) and len(candles) >= 2:
                curr = candles[0]
                last_price = float(curr[4])
                open_1m = float(curr[3])
                delta_1m = round(last_price - open_1m, 2)
                return last_price, delta_1m
    except Exception:
        pass
    return None, 0.0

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

def get_orderbook_snapshot(token_id):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2.5)
        if r.status_code == 200:
            book = r.json()
            bids = [b for b in book.get("bids", []) if 0.04 <= float(b["price"]) <= 0.99]
            asks = [a for a in book.get("asks", []) if 0.04 <= float(a["price"]) <= 0.99]
            if not bids or not asks:
                return None, None, 0.0
            bids_sorted = sorted(bids, key=lambda x: float(x["price"]), reverse=True)
            asks_sorted = sorted(asks, key=lambda x: float(x["price"]))
            best_bid = float(bids_sorted[0]["price"])
            best_ask = float(asks_sorted[0]["price"])
            top_asks = asks_sorted[:3]
            ask_depth_usd = sum(float(a["price"]) * float(a["size"]) for a in top_asks)
            return best_bid, best_ask, round(ask_depth_usd, 2)
    except Exception:
        pass
    return None, None, 0.0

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

def get_phase_cap(sec_left, round_limit):
    elapsed = 300 - sec_left
    if elapsed <= 90:
        return round_limit * 0.35, "Фаза 1: Старт (35%)"
    elif elapsed <= 210:
        return round_limit * 0.80, "Фаза 2: Набор (80%)"
    else:
        return round_limit * 1.00, "Фаза 3: Финиш (100%)"

def is_profit_locked(pos):
    if pos["spent"] <= 0:
        return False
    min_payout = min(pos["up_shares"], pos["down_shares"])
    return min_payout > pos["spent"]

with tab1:
    c1, c2, c3, c4 = st.columns(4)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 50.0, 2000.0, 250.0, step=25.0)
    max_push_price = c2.slider("Потолок цены входа (Push)", 0.65, 0.88, 0.80, 0.01)
    btc_brake = c3.number_input("Тормоз против свечи BTC ($)", 3.0, 40.0, 8.0, step=1.0)
    realistic_fill = c4.checkbox("Реалистичный недобор очереди", value=True)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить v29", use_container_width=True):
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
        state["wins"] = 0
        state["losses"] = 0
        state["orders_sent"] = 0
        state["orders_filled"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    btc_price, btc_1m = get_coinbase_btc_pulse()
    start_bal = state.get("start_balance", 5000.0)
    closed_pnl = state.get("closed_pnl", 0.0)
    closed_bank = start_bal + closed_pnl
    in_work = sum(p.get("spent", 0.0) for p in state["positions"].values())
    wins = state.get("wins", 0)
    losses = state.get("losses", 0)
    sent = state.get("orders_sent", 0)
    filled = state.get("orders_filled", 0)
    fill_pct = (filled / sent * 100.0) if sent > 0 else 100.0

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("💰 Итоговый банк (закрытые)", f"${closed_bank:,.2f}", f"{closed_pnl:+.2f}$ (0% фейк-бонусов)")
    m2.metric("💵 Свободно на счету", f"${state['balance']:,.2f}", f"В работе: -${in_work:,.2f}")
    m3.metric("📊 Раунды / Исполнение", f"{wins}W / {losses}L", f"Fill Rate: {fill_pct:.0f}%")
    if btc_price:
        m4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.2f}", f"1m: {btc_1m:+.2f}$")
    else:
        m4.metric("₿ Coinbase BTC/USD", "Нет связи", "Работа по стакану")

    markets = get_live_btc_5m_markets()
    if markets:
        t_now = markets[0]
        sec_l = int(t_now["sec_left"])
        mins, secs = divmod(max(0, sec_l), 60)
        cap_val, phase_name = get_phase_cap(sec_l, round_limit)
        st.markdown(f"### ⏱ Таймер раунда: `{mins:02d}:{secs:02d}` — {t_now['question']} | **{phase_name} (${cap_val:.0f})**")
        st.progress(min(1.0, max(0.0, (300 - sec_l) / 300.0)))
    else:
        st.warning("Ожидание ответа от Gamma API по рынку BTC 5m...")

    if state["positions"]:
        st.subheader("📊 Позиции в работе (с контролем гарантированной прибыли)")
        rows = []
        for pid, pos in state["positions"].items():
            locked = is_profit_locked(pos)
            min_pay = min(pos["up_shares"], pos["down_shares"])
            rows.append({
                "slug": pos["slug"],
                "Up доли": round(pos["up_shares"], 2),
                "Down доли": round(pos["down_shares"], 2),
                "Вложено ($)": round(pos["spent"], 2),
                "Мин. выплата ($)": round(min_pay, 2),
                "Защита прибыли": "✅ ЗАФИКСИРОВАНА" if locked else "🛡️ В РАБОТЕ"
            })
        st.dataframe(safe_df(pd.DataFrame(rows)), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал ордеров и официальных выплат")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

    if state["running"]:
        now_ts = time.time()
        now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

        # 1. Только официальный клиринг без угадывания победителя
        for pid in list(state["positions"].keys()):
            pos = state["positions"][pid]
            if now_ts - pos.get("end_ts", now_ts + 999) >= 35:
                real_win = check_official_winner(pos.get("slug", ""))
                if real_win is None:
                    continue

                payout = pos["up_shares"] if real_win == "Up" else pos["down_shares"]
                pnl = payout - pos["spent"]
                state["balance"] += payout
                state["closed_pnl"] = state.get("closed_pnl", 0.0) + pnl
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
                    "depth_usd": 0.0,
                    "pnl": round(pnl, 2),
                    "btc_1m": btc_1m
                })
                del state["positions"][pid]

        # 2. Активный цикл оригинала с 1-й секунды раунда
        if markets:
            target = markets[0]
            m_id = target["id"]
            sec_left = target["sec_left"]

            if 15 < sec_left <= 298:
                tokens = target["tokens"]
                up_bid, up_ask, up_depth = get_orderbook_snapshot(tokens[0]) if len(tokens) > 0 else (None, None, 0.0)
                dn_bid, dn_ask, dn_depth = get_orderbook_snapshot(tokens[1]) if len(tokens) > 1 else (None, None, 0.0)

                if up_bid is not None and up_ask is not None and dn_bid is not None and dn_ask is not None:
                    up_maker = round(min(up_ask - 0.01, up_bid + 0.01), 3) if (up_ask - up_bid) >= 0.02 else up_bid
                    dn_maker = round(min(dn_ask - 0.01, dn_bid + 0.01), 3) if (dn_ask - dn_bid) >= 0.02 else dn_bid

                    if m_id not in state["positions"]:
                        state["positions"][m_id] = {
                            "slug": target["slug"],
                            "question": target["question"],
                            "up_shares": 0.0,
                            "down_shares": 0.0,
                            "spent": 0.0,
                            "end_ts": target["end_ts"],
                            "last_up_bid": up_bid,
                            "last_dn_bid": dn_bid
                        }
                    pos = state["positions"][m_id]

                    # Защита гарантированной прибыли (пункт из аудита)
                    if not is_profit_locked(pos):
                        phase_cap, _ = get_phase_cap(sec_left, round_limit)
                        rem_limit = phase_cap - pos["spent"]

                        side = None
                        price = 0.0
                        depth = 0.0
                        phase = "MAKER_PUSH"
                        prev_bid = 0.0
                        curr_bid = 0.0

                        # А. Парный старт с 1-й секунды (первые 85 сек)
                        if pos["up_shares"] == 0 and sec_left > 215 and 0.15 <= up_maker <= 0.65:
                            side, price, depth, phase = "Up", up_maker, up_depth, "MAKER_START"
                            prev_bid, curr_bid = pos.get("last_up_bid", up_bid), up_bid
                        elif pos["down_shares"] == 0 and sec_left > 215 and 0.15 <= dn_maker <= 0.65:
                            side, price, depth, phase = "Down", dn_maker, dn_depth, "MAKER_START"
                            prev_bid, curr_bid = pos.get("last_dn_bid", dn_bid), dn_bid
                        else:
                            # Б. Дешевый хедж при сильном перекосе
                            total_sh = pos["up_shares"] + pos["down_shares"]
                            ratio = min(pos["up_shares"], pos["down_shares"]) / total_sh if total_sh > 0 else 0.5
                            min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
                            min_p = up_maker if min_side == "Up" else dn_maker
                            min_d = up_depth if min_side == "Up" else dn_depth

                            if ratio < 0.25 and 0.08 <= min_p <= 0.28 and sec_left > 25:
                                side, price, depth, phase = min_side, min_p, min_d, "MAKER_HEDGE"
                                prev_bid = pos.get("last_up_bid", up_bid) if min_side == "Up" else pos.get("last_dn_bid", dn_bid)
                                curr_bid = up_bid if min_side == "Up" else dn_bid
                            elif sec_left > 25:
                                # В. Активный набор лидера по стакану с тормозом против резких свечей BTC
                                if up_maker >= dn_maker and 0.51 <= up_maker <= max_push_price:
                                    if btc_1m >= -btc_brake:
                                        side, price, depth, phase = "Up", up_maker, up_depth, "MAKER_PUSH"
                                        prev_bid, curr_bid = pos.get("last_up_bid", up_bid), up_bid
                                elif dn_maker > up_maker and 0.51 <= dn_maker <= max_push_price:
                                    if btc_1m <= btc_brake:
                                        side, price, depth, phase = "Down", dn_maker, dn_depth, "MAKER_PUSH"
                                        prev_bid, curr_bid = pos.get("last_dn_bid", dn_bid), dn_bid

                        if side and rem_limit >= 10.0 and state["balance"] >= 10.0 and depth >= 10.0:
                            l_min = int(state.get("lot_min", 14))
                            l_max = int(state.get("lot_max", 45))
                            raw_lot = float(random.randint(min(l_min, l_max), max(l_min, l_max)))
                            if phase in ("MAKER_START", "MAKER_HEDGE"):
                                raw_lot = min(raw_lot, 28.0)

                            # Ограничение объемом реального стакана CLOB (не более 70% доступной глубины)
                            max_book_lot = round(depth * 0.70, 2)
                            actual_usdc = min(raw_lot, rem_limit, state["balance"], max_book_lot)

                            if actual_usdc >= 10.0:
                                state["orders_sent"] = state.get("orders_sent", 0) + 1
                                filled_ok = True
                                if realistic_fill and curr_bid > prev_bid + 0.01:
                                    if random.random() < 0.45:
                                        filled_ok = False

                                if filled_ok:
                                    state["orders_filled"] = state.get("orders_filled", 0) + 1
                                    shares = round(actual_usdc / price, 2)
                                    state["balance"] -= actual_usdc
                                    pos["spent"] += actual_usdc
                                    if side == "Up":
                                        pos["up_shares"] += shares
                                    else:
                                        pos["down_shares"] += shares

                                    state["history"].insert(0, {
                                        "time": now_str,
                                        "market": target["question"][:28],
                                        "action": f"{phase} {side}",
                                        "usdc": round(actual_usdc, 2),
                                        "price": round(price, 3),
                                        "depth_usd": depth,
                                        "pnl": 0.0,
                                        "btc_1m": btc_1m
                                    })

                    pos["last_up_bid"] = up_bid
                    pos["last_dn_bid"] = dn_bid

        save_state(state)
        time.sleep(6)
        st.rerun()

with tab2:
    st.subheader("🧬 Калибровка диапазона лотов по публичным сделкам")
    wallet_in = st.text_input("Адрес кошелька Polymarket", value=TARGET_WALLET)
    if st.button("🔍 Загрузить сделки и обновить диапазон лотов"):
        try:
            r = requests.get(f"{DATA_API}/trades", params={"user": wallet_in.strip(), "limit": 150}, timeout=8)
            if r.status_code == 200:
                trades = r.json()
                if trades and isinstance(trades, list):
                    df_t = pd.DataFrame(trades)
                    usdc_list = []
                    for _, row in df_t.iterrows():
                        sz = float(row.get("size", 0))
                        pr = float(row.get("price", 0))
                        if sz > 0 and pr > 0:
                            usdc_list.append(sz * pr)
                    if usdc_list:
                        s_u = pd.Series(usdc_list)
                        q25 = max(10.0, round(float(s_u.quantile(0.25)), 0))
                        q75 = min(80.0, max(q25 + 10.0, round(float(s_u.quantile(0.75)), 0)))
                        state["lot_min"] = q25
                        state["lot_max"] = q75
                        save_state(state)
                        st.success(f"Диапазон лотов обновлен: ${q25:.0f} — ${q75:.0f} (проанализировано {len(usdc_list)} сделок)")
                        st.dataframe(safe_df(df_t.head(20)), use_container_width=True)
                else:
                    st.warning("Сделки по этому адресу не найдены.")
        except Exception as e:
            st.error(f"Ошибка загрузки: {e}")
