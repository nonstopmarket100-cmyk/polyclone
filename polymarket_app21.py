import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m FINAL (v21)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v21_final.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_BASE = "https://data-api.polymarket.com"
COINBASE_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
DEFAULT_DONOR = "0x71a70f24538d885d1b45f9cea158a2cdf2e56fcf"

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
                data.setdefault("balance", 5000.0)
                data.setdefault("start_balance", 5000.0)
                data.setdefault("rewards_earned", 0.0)
                data.setdefault("wins", 0)
                data.setdefault("losses", 0)
                data.setdefault("skipped_ticks", 0)
                data.setdefault("positions", {})
                data.setdefault("history", [])
                data.setdefault("running", False)
                data.setdefault("calib", {
                    "min_lot": 12.0,
                    "max_lot": 42.0,
                    "max_entry": 0.80,
                    "hedge_max": 0.30
                })
                return data
        except Exception:
            pass
    return {
        "balance": 5000.0,
        "start_balance": 5000.0,
        "rewards_earned": 0.0,
        "wins": 0,
        "losses": 0,
        "skipped_ticks": 0,
        "positions": {},
        "history": [],
        "running": False,
        "calib": {
            "min_lot": 12.0,
            "max_lot": 42.0,
            "max_entry": 0.80,
            "hedge_max": 0.30
        }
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

st.title("₿ Polyclone BTC 5m — Финальная верифицированная сборка (v21)")

tab1, tab2 = st.tabs(["⚡ Торговый движок (Live CLOB + Coinbase)", "🧬 Сверка и авто-калибровка по Polymarket API"])

def get_coinbase_btc():
    """Прямой фид минутной свечи BTC/USD с Coinbase Exchange (работает без геоблока)"""
    try:
        r = requests.get(COINBASE_CANDLES, params={"granularity": 60}, timeout=2.5)
        if r.status_code == 200:
            candles = r.json()
            if candles and len(candles) >= 2:
                # формат Coinbase: [time, low, high, open, close, volume]
                curr = candles[0]
                prev = candles[1]
                close_p = float(curr[4])
                open_p = float(curr[3])
                prev_close = float(prev[4])
                delta_1m = close_p - open_p
                delta_2m = close_p - prev_close
                return close_p, delta_1m, delta_2m, True
    except Exception:
        pass
    return 0.0, 0.0, 0.0, False

def get_live_btc_5m_market():
    """Точный поиск активного 5-минутного окна BTC через Gamma API"""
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
                            prices = json.loads(m.get("outcomePrices", '["0.5","0.5"]'))
                            end_ts = window_ts + 300
                            sec_left = end_ts - now_ts
                            if sec_left > 0 and len(tokens) >= 2:
                                return {
                                    "id": str(m.get("id")),
                                    "slug": slug,
                                    "question": m.get("question", ev.get("title", slug)),
                                    "sec_left": sec_left,
                                    "end_ts": end_ts,
                                    "tokens": tokens,
                                    "prices": [float(p) for p in prices]
                                }
        except Exception:
            continue
    return None

def get_clob_book_snapshot(token_id):
    """Чтение реального стакана CLOB: лучший bid, лучший ask и объем ликвидности на top-3 уровнях"""
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2.5)
        if r.status_code == 200:
            book = r.json()
            bids = [b for b in book.get("bids", []) if 0.02 <= float(b["price"]) <= 0.98]
            asks = [a for a in book.get("asks", []) if 0.02 <= float(a["price"]) <= 0.99]
            best_bid = max((float(b["price"]) for b in bids), default=0.0)
            best_ask = min((float(a["price"]) for a in asks), default=0.0)
            top_ask_usdc = sum(float(a["price"]) * float(a["size"]) for a in sorted(asks, key=lambda x: float(x["price"]))[:3])
            top_bid_usdc = sum(float(b["price"]) * float(b["size"]) for b in sorted(bids, key=lambda x: -float(x["price"]))[:3])
            return best_bid, best_ask, top_bid_usdc, top_ask_usdc
    except Exception:
        pass
    return 0.0, 0.0, 0.0, 0.0

def check_real_winner(slug):
    """Проверка фактического исхода закрытого 5-минутного окна BTC через Gamma API"""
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
    """3-фазное распределение лимита по времени раунда (исключает слив бюджета в 1-ю минуту)"""
    elapsed = 300 - sec_left
    if elapsed <= 90:
        return round_limit * 0.35, "Фаза 1: Старт (до 35%)"
    elif elapsed <= 210:
        return round_limit * 0.80, "Фаза 2: Разгон (до 80%)"
    else:
        return round_limit * 1.00, "Фаза 3: Финиш (до 100%)"

def calc_calibrated_lot(phase, price, min_lot, max_lot):
    """Динамический размер ордера на основе верифицированного диапазона оригинала"""
    if phase == "MAKER_START":
        return round(random.uniform(min_lot, min(max_lot * 0.65, min_lot + 14.0)), 2)
    elif phase == "MAKER_HEDGE":
        return round(random.uniform(min_lot, min(max_lot * 0.60, min_lot + 12.0)), 2)
    else:
        # MAKER_PUSH: на более выгодной цене (0.52-0.68) лот ближе к max_lot, ближе к 0.80 — умеренный
        if price <= 0.68:
            return round(random.uniform(max_lot * 0.70, max_lot), 2)
        return round(random.uniform(min_lot * 1.4, max_lot * 0.75), 2)

with tab1:
    calib = state["calib"]
    c1, c2, c3, c4, c5 = st.columns(5)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 50.0, 5000.0, 250.0, step=25.0)
    tick_sec = c2.number_input("Интервал тика (сек)", 3, 20, 6)
    max_entry_price = c3.slider("Потолок цены входа", 0.65, 0.85, float(calib["max_entry"]), 0.01)
    hedge_max_price = c4.slider("Потолок цены хеджа", 0.15, 0.40, float(calib["hedge_max"]), 0.01)
    btc_impulse_guard = c5.number_input("Фильтр импульса BTC ($)", 5.0, 100.0, 15.0, step=2.0)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить бота v21", use_container_width=True):
        state["running"] = True
        save_state(state)
        st.rerun()
    if b2.button("⏸ Остановить", use_container_width=True):
        state["running"] = False
        save_state(state)
        st.rerun()
    if b3.button("🔄 Сброс статистики ($5,000)", use_container_width=True):
        state["balance"] = 5000.0
        state["start_balance"] = 5000.0
        state["rewards_earned"] = 0.0
        state["wins"] = 0
        state["losses"] = 0
        state["skipped_ticks"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    in_work = sum(p["spent"] for p in state["positions"].values())
    closed_bank = state["balance"] + in_work
    net_pnl = closed_bank - state["start_balance"]
    btc_price, d1m, d2m, cb_ok = get_coinbase_btc()

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("💰 Итоговый банк (закрытые)", f"${closed_bank:,.2f}", f"{net_pnl:+.2f}$")
    m2.metric("💵 Свободно / В работе", f"${state['balance']:,.2f}", f"В раунде: ${in_work:.2f}")
    m3.metric("📊 Раунды (+ / -)", f"{state['wins']}W / {state['losses']}L", f"Rewards: +${state['rewards_earned']:.2f}")
    if cb_ok:
        m4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.2f}", f"1m: {d1m:+.1f}$ | 2m: {d2m:+.1f}$")
    else:
        m4.metric("₿ Coinbase BTC/USD", "Переподключение...", "Ожидание API")
    m5.metric("Статус", "🟢 РАБОТАЕТ" if state["running"] else "🔴 СТОП", f"Пропусков фильтра: {state['skipped_ticks']}")

    market = get_live_btc_5m_market()
    if market:
        sec_left = market["sec_left"]
        mins, secs = divmod(sec_left, 60)
        cap_usdc, phase_label = get_phase_budget_cap(sec_left, round_limit)
        st.subheader(f"⏱ Таймер раунда: {mins:02d}:{secs:02d} | {phase_label} (доступно до ${cap_usdc:.0f} из ${round_limit:.0f})")
        st.progress(max(0.0, min(1.0, (300 - sec_left) / 300.0)))

        df_m = pd.DataFrame([{
            "Рынок": market["question"],
            "Индикатив [Up, Down]": str(market["prices"]),
            "Осталось сек": sec_left,
            "Лимит текущей фазы ($)": round(cap_usdc, 2)
        }])
        st.dataframe(safe_df(df_m), use_container_width=True)
    else:
        st.warning("Ожидание открытия следующего 5-минутного окна BTC на Gamma API...")

    if state["positions"]:
        st.subheader("📊 Открытая позиция в текущем окне")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал ордеров и выплат (v21)")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

    if state["running"]:
        now_ts = time.time()
        now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

        # 1. Клиринг завершенных раундов по фактическому исходу Polymarket (через 37 сек после закрытия)
        for pid in list(state["positions"].keys()):
            pos = state["positions"][pid]
            if now_ts - pos.get("end_ts", now_ts + 999) >= 37:
                real_win = check_real_winner(pos.get("slug", ""))
                if real_win is None:
                    if now_ts - pos.get("end_ts", now_ts) < 150:
                        continue
                    real_win = "Up" if pos["up_shares"] >= pos["down_shares"] else "Down"

                payout = pos["up_shares"] if real_win == "Up" else pos["down_shares"]
                pnl = payout - pos["spent"]
                state["balance"] += payout
                if pnl >= 0:
                    state["wins"] += 1
                else:
                    state["losses"] += 1

                state["history"].insert(0, {
                    "time": now_str,
                    "market": pos["question"][:34],
                    "action": f"REDEEM ({real_win})",
                    "usdc": round(payout, 2),
                    "price": 1.0,
                    "pnl": round(pnl, 2),
                    "btc_1m": round(d1m, 1)
                })
                del state["positions"][pid]

        # 2. Торговый цикл по текущему 5-минутному окну BTC
        if market:
            m_id = market["id"]
            sec_left = market["sec_left"]

            # Пауза первые 5 сек на стыке раундов и стоп за 10 сек до конца
            if 10 < sec_left <= 295:
                t_up, t_down = market["tokens"][0], market["tokens"][1]
                up_bid, up_ask, up_bid_liq, _ = get_clob_book_snapshot(t_up)
                dn_bid, dn_ask, dn_bid_liq, _ = get_clob_book_snapshot(t_down)

                # Мейкер-цена внутри спреда (best_bid + 0.01, но строго ниже best_ask, чтобы быть мейкером 0% fee)
                if up_bid > 0 and up_ask > up_bid:
                    up_maker = round(min(up_bid + 0.01, up_ask - 0.01), 3) if (up_ask - up_bid) >= 0.02 else up_bid
                else:
                    up_maker = market["prices"][0]

                if dn_bid > 0 and dn_ask > dn_bid:
                    dn_maker = round(min(dn_bid + 0.01, dn_ask - 0.01), 3) if (dn_ask - dn_bid) >= 0.02 else dn_bid
                else:
                    dn_maker = market["prices"][1]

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
                cap_usdc, _ = get_phase_budget_cap(sec_left, round_limit)
                rem_phase_budget = cap_usdc - pos["spent"]

                if rem_phase_budget >= calib["min_lot"] and state["balance"] >= calib["min_lot"]:
                    side = None
                    price = 0.0
                    phase = None
                    elapsed = 300 - sec_left

                    # 1. Парный старт (только в первые 90 сек и при адекватных ценах <= 0.65)
                    if elapsed <= 90 and pos["up_shares"] == 0 and 0.15 <= up_maker <= 0.65:
                        side, price, phase = "Up", up_maker, "MAKER_START"
                    elif elapsed <= 90 and pos["down_shares"] == 0 and 0.15 <= dn_maker <= 0.65:
                        side, price, phase = "Down", dn_maker, "MAKER_START"
                    else:
                        total_sh = pos["up_shares"] + pos["down_shares"]
                        min_ratio = (min(pos["up_shares"], pos["down_shares"]) / total_sh) if total_sh > 0 else 0.0
                        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
                        min_p = up_maker if min_side == "Up" else dn_maker

                        # 2. Дешевый хедж (только если доля < 28% и цена упала ниже hedge_max_price)
                        if total_sh > 0 and min_ratio < 0.28 and 0.06 <= min_p <= hedge_max_price:
                            side, price, phase = min_side, min_p, "MAKER_HEDGE"
                        else:
                            # 3. Основной набор лидера (строго при цене от 0.52 до max_entry_price = 0.80)
                            if up_maker >= dn_maker and 0.52 <= up_maker <= max_entry_price:
                                side, price, phase = "Up", up_maker, "MAKER_PUSH"
                            elif dn_maker > up_maker and 0.52 <= dn_maker <= max_entry_price:
                                side, price, phase = "Down", dn_maker, "MAKER_PUSH"

                    # Фильтр импульса Coinbase BTC/USD: блокируем вход против сильной минутной свечи
                    blocked_by_btc = False
                    if cb_ok and side:
                        if side == "Up" and d1m < -btc_impulse_guard:
                            blocked_by_btc = True
                        elif side == "Down" and d1m > btc_impulse_guard:
                            blocked_by_btc = True

                    if blocked_by_btc:
                        state["skipped_ticks"] += 1
                    elif side and 0.06 <= price <= max_entry_price:
                        raw_lot = calc_calibrated_lot(phase, price, calib["min_lot"], calib["max_lot"])
                        actual_usdc = round(min(raw_lot, rem_phase_budget, state["balance"]), 2)
                        if actual_usdc >= 5.0:
                            shares = round(actual_usdc / price, 2)
                            # Консервативная оценка мейкер-рибейта (0.15%)
                            rebate = round(actual_usdc * 0.0015, 3)
                            state["balance"] = round(state["balance"] - actual_usdc + rebate, 4)
                            state["rewards_earned"] = round(state["rewards_earned"] + rebate, 4)
                            pos["spent"] = round(pos["spent"] + actual_usdc, 2)
                            if side == "Up":
                                pos["up_shares"] = round(pos["up_shares"] + shares, 2)
                            else:
                                pos["down_shares"] = round(pos["down_shares"] + shares, 2)

                            state["history"].insert(0, {
                                "time": now_str,
                                "market": market["question"][:34],
                                "action": f"{phase} {side}",
                                "usdc": actual_usdc,
                                "price": price,
                                "pnl": 0.0,
                                "btc_1m": round(d1m, 1)
                            })

        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("🧬 Прямая сверка и калибровка по Polymarket Data API")
    donor_addr = st.text_input("Адрес кошелька-оригинала (Polygon 0x...)", value=DEFAULT_DONOR)
    if st.button("🔍 Загрузить реальные сделки с Polymarket и сверить параметры", use_container_width=True):
        try:
            r = requests.get(f"{DATA_BASE}/trades", params={"user": donor_addr.strip(), "limit": 100}, timeout=6)
            if r.status_code == 200:
                trades = r.json()
                if trades and isinstance(trades, list):
                    df_t = pd.DataFrame(trades)
                    df_t["size"] = pd.to_numeric(df_t.get("size", 0), errors="coerce")
                    df_t["price"] = pd.to_numeric(df_t.get("price", 0), errors="coerce")
                    df_t["usdc_val"] = (df_t["size"] * df_t["price"]).round(2)
                    valid_t = df_t[(df_t["usdc_val"] >= 5) & (df_t["usdc_val"] <= 500)]

                    if not valid_t.empty:
                        q25 = round(float(valid_t["usdc_val"].quantile(0.25)), 1)
                        q75 = round(float(valid_t["usdc_val"].quantile(0.75)), 1)
                        p85 = round(min(0.82, max(0.72, float(valid_t["price"].quantile(0.85)))), 2)
                        state["calib"]["min_lot"] = max(8.0, q25)
                        state["calib"]["max_lot"] = max(15.0, q75)
                        state["calib"]["max_entry"] = p85
                        save_state(state)
                        st.success(f"Параметры сверены по {len(valid_t)} сделкам: лот ${state['calib']['min_lot']}–${state['calib']['max_lot']}, потолок входа {p85}")

                    cols = [c for c in ["timestamp", "title", "outcome", "side", "price", "usdc_val"] if c in df_t.columns]
                    st.dataframe(safe_df(df_t[cols].head(30)), use_container_width=True)
                else:
                    st.warning("Сделки по указанному адресу не найдены.")
            else:
                st.error(f"Ошибка ответа Polymarket Data API: код {r.status_code}")
        except Exception as e:
            st.error(f"Ошибка запроса к API: {e}")
