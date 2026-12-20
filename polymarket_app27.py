import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v27 Strict Audit)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v27.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_API_BASE = "https://data-api.polymarket.com"
COINBASE_CANDLES_URL = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
TARGET_WALLET = "0x71a70f24538d885d1b45f9cea158a2cdf2e56fcf"

def safe_df(df):
    if df is None or df.empty:
        return pd.DataFrame()
    df_copy = df.copy()
    for col in df_copy.columns:
        if df_copy[col].dtype == "object":
            df_copy[col] = df_copy[col].astype(str)
    return df_copy

def default_state():
    return {
        "balance": 5000.0,
        "start_balance": 5000.0,
        "positions": {},
        "history": [],
        "running": False,
        "wins": 0,
        "losses": 0,
        "skips": 0,
        "fills": 0,
        "lot_min": 12,
        "lot_max": 42,
        "max_entry_price": 0.78
    }

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                base = default_state()
                base.update(data)
                return base
        except Exception:
            pass
    return default_state()

def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

if "state" not in st.session_state:
    st.session_state.state = load_state()
state = st.session_state.state

st.title("₿ Polyclone: Строгий Аудит-Симулятор BTC 5m (v27)")

tab1, tab2, tab3 = st.tabs([
    "📡 Живой симулятор (Строгий режим v27)",
    "🔥 Пакетный стресс-тест",
    "🧬 Статистика кошелька-ориентира"
])

def get_coinbase_btc_pulse():
    try:
        r = requests.get(COINBASE_CANDLES_URL, params={"granularity": 60}, timeout=3)
        if r.status_code == 200:
            candles = r.json()
            if isinstance(candles, list) and len(candles) >= 2:
                c0 = candles[0]
                c1 = candles[1]
                price_now = float(c0[4])
                delta_1m = price_now - float(c0[3])
                delta_2m = price_now - float(c1[3])
                return price_now, round(delta_1m, 2), round(delta_2m, 2)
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

def get_orderbook_snapshot(token_id, fallback_price):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2)
        if r.status_code == 200:
            book = r.json()
            bids = [
                (float(b["price"]), float(b["size"]))
                for b in book.get("bids", [])
                if 0.03 <= float(b["price"]) <= 0.98 and float(b["size"]) > 0
            ]
            asks = [
                (float(a["price"]), float(a["size"]))
                for a in book.get("asks", [])
                if 0.04 <= float(a["price"]) <= 0.99 and float(a["size"]) > 0
            ]
            best_bid = max(bids, key=lambda x: x[0])[0] if bids else None
            best_ask = min(asks, key=lambda x: x[0])[0] if asks else None
            ask_depth_usd = sum(p * s for p, s in sorted(asks, key=lambda x: x[0])[:3])

            if best_bid is not None and best_ask is not None:
                spread = best_ask - best_bid
                maker_price = round(min(best_bid + 0.01, best_ask - 0.01), 3) if spread >= 0.02 else best_bid
                return maker_price, best_bid, best_ask, round(ask_depth_usd, 2), True
            elif best_ask is not None:
                return round(max(0.05, best_ask - 0.01), 3), None, best_ask, round(ask_depth_usd, 2), True
    except Exception:
        pass
    return fallback_price, None, None, 0.0, False

def check_official_winner(slug):
    try:
        r = requests.get(f"{GAMMA_BASE}/events", params={"slug": slug}, timeout=3)
        if r.status_code == 200:
            data = r.json()
            if data and isinstance(data, list):
                markets = data[0].get("markets", [])
                if markets:
                    m = markets[0]
                    prices = [float(p) for p in json.loads(m.get("outcomePrices", '["0.5","0.5"]'))]
                    if prices[0] >= 0.99:
                        return "Up"
                    elif prices[1] >= 0.99:
                        return "Down"
    except Exception:
        pass
    return None

def simulate_realistic_maker_fill(maker_price, prev_price, ask_depth_usd, desired_usdc, is_hedge):
    if ask_depth_usd <= 5.0:
        return 0.0, "NO_DEPTH"

    # Ограничение объёма доступной ликвидностью в первых 3 уровнях стакана (не более 35% глубины)
    capped_usdc = min(desired_usdc, round(ask_depth_usd * 0.35, 2))
    if capped_usdc < 5.0:
        return 0.0, "LOW_LIQUIDITY"

    # Моделирование очереди мейкер-заявок:
    # Если цена уже убежала вверх относительно прошлого тика, лимитка не успевает исполниться в 55% случаев
    if prev_price is not None and maker_price > prev_price + 0.005 and not is_hedge:
        if random.random() > 0.45:
            return 0.0, "MAKER_UNFILLED"
    elif not is_hedge:
        # Даже на стабильной цене мейкер в очереди забирается примерно в 75% тиков
        if random.random() > 0.75:
            return 0.0, "MAKER_QUEUE_MISS"

    return capped_usdc, "FILLED"

def evaluate_live_tick(state, round_limit, tick_sec, hedge_ratio, btc_brake, max_price_cap, strict_fill_sim):
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")
    btc_price, btc_1m, btc_2m = get_coinbase_btc_pulse()

    # 1. СТРОГИЙ КЛИРИНГ: выплата начисляется ТОЛЬКО после официального подтверждения победителя в Gamma API
    for pid in list(state["positions"].keys()):
        pos = state["positions"][pid]
        if now_ts - pos.get("end_ts", now_ts + 999) >= 35:
            official_win = check_official_winner(pos.get("slug", ""))
            if official_win is None:
                # Никакого угадывания победителя по размеру позиции — ждём официальный исход от Polymarket
                continue

            payout = pos["up_shares"] if official_win == "Up" else pos["down_shares"]
            pnl = payout - pos["spent"]
            state["balance"] += payout
            if pnl >= 0:
                state["wins"] = state.get("wins", 0) + 1
            else:
                state["losses"] = state.get("losses", 0) + 1

            state["history"].insert(0, {
                "time": now_str,
                "market": pos["question"][:30],
                "action": f"REDEEM ({official_win})",
                "usdc": round(payout, 2),
                "price": 1.0,
                "pnl": round(pnl, 2),
                "btc_1m": btc_1m
            })
            del state["positions"][pid]

    markets = get_live_btc_5m_markets()
    if not markets:
        return markets, btc_price, btc_1m, btc_2m

    target = markets[0]
    m_id = target["id"]
    sec_left = target["sec_left"]

    if sec_left <= 25:
        return markets, btc_price, btc_1m, btc_2m

    tokens = target["tokens"]
    up_p, up_bid, up_ask, up_depth, up_ok = get_orderbook_snapshot(tokens[0], target["prices"][0]) if len(tokens) > 0 else (target["prices"][0], None, None, 0.0, False)
    down_p, down_bid, down_ask, down_depth, down_ok = get_orderbook_snapshot(tokens[1], target["prices"][1]) if len(tokens) > 1 else (target["prices"][1], None, None, 0.0, False)

    if not (up_ok and down_ok):
        return markets, btc_price, btc_1m, btc_2m

    if not (0.06 <= up_p <= 0.98 and 0.06 <= down_p <= 0.98):
        return markets, btc_price, btc_1m, btc_2m

    if m_id not in state["positions"]:
        state["positions"][m_id] = {
            "slug": target["slug"],
            "question": target["question"],
            "up_shares": 0.0,
            "down_shares": 0.0,
            "spent": 0.0,
            "end_ts": target["end_ts"],
            "prev_up": up_p,
            "prev_down": down_p,
            "locked_profit": False
        }
    pos = state["positions"][m_id]

    # 2. ЗАЩИТА ГАРАНТИРОВАННОЙ ПРИБЫЛИ (Guaranteed Profit Lock):
    # Если минимальная выплата при ЛЮБОМ исходе уже превышает затраты, запрещаем дальнейшие покупки, чтобы не сломать арбитражный плюс
    min_guaranteed_payout = min(pos["up_shares"], pos["down_shares"])
    if pos["spent"] > 0 and min_guaranteed_payout > pos["spent"] + 1.0:
        pos["locked_profit"] = True
        pos["prev_up"] = up_p
        pos["prev_down"] = down_p
        return markets, btc_price, btc_1m, btc_2m

    # 3. 3-ФАЗНОЕ РАСПРЕДЕЛЕНИЕ БЮДЖЕТА
    if sec_left > 210:
        phase_cap = round_limit * 0.35
    elif sec_left > 90:
        phase_cap = round_limit * 0.80
    else:
        phase_cap = round_limit

    rem_limit = phase_cap - pos["spent"]
    if rem_limit < 8.0 or state["balance"] < 8.0:
        pos["prev_up"] = up_p
        pos["prev_down"] = down_p
        return markets, btc_price, btc_1m, btc_2m

    side = None
    price = 0.0
    depth = 0.0
    prev_p = None
    phase = "MAKER_PUSH"
    is_hedge = False

    # Парный старт только в первые 75 секунд по адекватным ценам
    if sec_left >= 225 and pos["up_shares"] == 0 and 0.20 <= up_p <= 0.62:
        side, price, depth, prev_p, phase = "Up", up_p, up_depth, pos.get("prev_up"), "MAKER_START"
    elif sec_left >= 225 and pos["down_shares"] == 0 and 0.20 <= down_p <= 0.62:
        side, price, depth, prev_p, phase = "Down", down_p, down_depth, pos.get("prev_down"), "MAKER_START"
    else:
        total_sh = pos["up_shares"] + pos["down_shares"]
        ratio = min(pos["up_shares"], pos["down_shares"]) / total_sh if total_sh > 0 else 0
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_price = up_p if min_side == "Up" else down_p
        min_depth = up_depth if min_side == "Up" else down_depth
        min_prev = pos.get("prev_up") if min_side == "Up" else pos.get("prev_down")

        # Дешевый хедж (только если улучшает гарантированную выплату и не дороже 0.26)
        if total_sh > 0 and ratio < hedge_ratio and 0.07 <= min_price <= 0.26:
            side, price, depth, prev_p, phase, is_hedge = min_side, min_price, min_depth, min_prev, "MAKER_HEDGE", True
        elif sec_left >= 35:
            if up_p >= down_p and 0.51 <= up_p <= max_price_cap:
                if btc_1m >= -btc_brake:
                    side, price, depth, prev_p, phase = "Up", up_p, up_depth, pos.get("prev_up"), "MAKER_PUSH"
            elif down_p > up_p and 0.51 <= down_p <= max_price_cap:
                if btc_1m <= btc_brake:
                    side, price, depth, prev_p, phase = "Down", down_p, down_depth, pos.get("prev_down"), "MAKER_PUSH"

    pos["prev_up"] = up_p
    pos["prev_down"] = down_p

    if not side:
        return markets, btc_price, btc_1m, btc_2m

    l_min = int(state.get("lot_min", 12))
    l_max = int(state.get("lot_max", 42))
    if phase == "MAKER_START":
        desired_usdc = float(random.randint(max(8, l_min), max(12, int((l_min + l_max) * 0.6))))
    elif phase == "MAKER_HEDGE":
        desired_usdc = float(random.randint(max(8, l_min), max(10, int(l_max * 0.65))))
    else:
        desired_usdc = float(random.randint(max(12, int((l_min + l_max) * 0.55)), max(15, l_max)))

    desired_usdc = min(desired_usdc, rem_limit, state["balance"])

    if strict_fill_sim:
        actual_usdc, fill_status = simulate_realistic_maker_fill(price, prev_p, depth, desired_usdc, is_hedge)
        if actual_usdc < 5.0:
            state["skips"] = state.get("skips", 0) + 1
            return markets, btc_price, btc_1m, btc_2m
    else:
        capped = min(desired_usdc, round(depth * 0.50, 2))
        if capped < 5.0:
            state["skips"] = state.get("skips", 0) + 1
            return markets, btc_price, btc_1m, btc_2m
        actual_usdc = capped

    shares = round(actual_usdc / price, 2)
    state["balance"] -= actual_usdc
    state["fills"] = state.get("fills", 0) + 1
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
        "btc_1m": btc_1m
    })
    return markets, btc_price, btc_1m, btc_2m

with tab1:
    c1, c2, c3, c4, c5 = st.columns(5)
    round_limit = c1.number_input("Лимит на раунд ($)", 50.0, 2000.0, 250.0, step=25.0)
    tick_sec = c2.number_input("Интервал тика (сек)", 3, 20, 6)
    max_price_cap = c3.slider("Макс. цена входа", 0.65, 0.85, float(state.get("max_entry_price", 0.78)), 0.01)
    btc_brake = c4.number_input("Тормоз против BTC ($)", 2.0, 30.0, 6.0, step=1.0)
    strict_fill_sim = c5.checkbox("Реалистичный недобор очереди", value=True)
    hedge_ratio = 0.26

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить v27", use_container_width=True):
        state["running"] = True
        save_state(state)
        st.rerun()
    if b2.button("⏸ Остановить", use_container_width=True):
        state["running"] = False
        save_state(state)
        st.rerun()
    if b3.button("🔄 Сброс ($5,000)", use_container_width=True):
        keep_min, keep_max = state.get("lot_min", 12), state.get("lot_max", 42)
        state.clear()
        state.update(default_state())
        state["lot_min"], state["lot_max"] = keep_min, keep_max
        save_state(state)
        st.rerun()

    markets, btc_price, btc_1m, btc_2m = (
        evaluate_live_tick(state, round_limit, tick_sec, hedge_ratio, btc_brake, max_price_cap, strict_fill_sim)
        if state["running"]
        else (get_live_btc_5m_markets(), *get_coinbase_btc_pulse())
    )
    if state["running"]:
        save_state(state)

    in_work = sum(p.get("spent", 0.0) for p in state["positions"].values())
    closed_equity = state["balance"] + in_work
    start_bal = state.get("start_balance", 5000.0)
    total_orders = state.get("fills", 0) + state.get("skips", 0)
    fill_rate = (state.get("fills", 0) / total_orders * 100.0) if total_orders > 0 else 100.0

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("💰 Итоговый банк (закрытые)", f"${closed_equity:,.2f}", f"{closed_equity - start_bal:+.2f}$")
    m2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"В раунде: -${in_work:,.2f}")
    m3.metric("📊 Раунды / Fill Rate", f"{state.get('wins', 0)}W / {state.get('losses', 0)}L", f"Исполнение: {fill_rate:.0f}%")
    if btc_price:
        m4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.2f}", f"1m: {btc_1m:+.2f}$ | 2m: {btc_2m:+.2f}$")
    else:
        m4.metric("₿ Coinbase BTC/USD", "Нет связи", "Проверьте сеть")
    m5.metric("🎁 Фейковые ребейты", "$0.00 (Откл.)", "Только чистый PnL")

    if markets:
        cur = markets[0]
        sec_left = max(0, int(cur["sec_left"]))
        mins, secs = divmod(sec_left, 60)
        if sec_left > 210:
            p_name = f"Фаза 1: Старт (35%) (${round_limit*0.35:.0f})"
        elif sec_left > 90:
            p_name = f"Фаза 2: Набор (80%) (${round_limit*0.80:.0f})"
        else:
            p_name = f"Фаза 3: Финиш (100%) (${round_limit:.0f})"

        st.markdown(f"### ⏱ Таймер: `{mins:02d}:{secs:02d}` — {cur['question']} | **{p_name}**")
        st.progress(min(1.0, max(0.0, (300 - sec_left) / 300.0)))

    if state["positions"]:
        st.subheader("📊 Позиции в работе (с расчётом защищённой прибыли)")
        rows = []
        for pid, p in state["positions"].items():
            min_pay = min(p["up_shares"], p["down_shares"])
            max_pay = max(p["up_shares"], p["down_shares"])
            rows.append({
                "Рынок": p["question"][:32],
                "Up долей": round(p["up_shares"], 2),
                "Down долей": round(p["down_shares"], 2),
                "Вложено ($)": round(p["spent"], 2),
                "Мин. выплата ($)": round(min_pay, 2),
                "Макс. выплата ($)": round(max_pay, 2),
                "Защита прибыли": "✅ ЗАФИКСИРОВАНА" if p.get("locked_profit") else "⏳ В наборе"
            })
        st.dataframe(safe_df(pd.DataFrame(rows)), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал ордеров и официальных выплат (0% фейковых бонусов)")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

    if state["running"]:
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("🔥 Пакетный стресс-тест на 20–100 раундов (с учётом недобора лимиток)")
    sc1, sc2, sc3 = st.columns(3)
    n_rounds = sc1.slider("Количество раундов", 10, 100, 20, step=5)
    fill_prob = sc2.slider("Исполнение трендовых заявок (%)", 30, 90, 55)
    rev_prob = sc3.slider("Доля резких разворотов (%)", 10, 40, 20)

    if st.button("🔥 Запустить стресс-тест v27", use_container_width=True):
        sim_rows = []
        cum_pnl = 0.0
        for r_idx in range(1, n_rounds + 1):
            roll = random.random() * 100
            if roll < rev_prob:
                scenario = "REVERSAL"
                ticks_side = ["Up"] * 12 + ["Down"] * 6
                ticks_price = [0.55 + i * 0.02 for i in range(12)] + [0.60 + i * 0.05 for i in range(6)]
                winner = "Down"
            elif roll < rev_prob + 25:
                scenario = "CHOP"
                ticks_side = ["Up" if i % 2 == 0 else "Down" for i in range(18)]
                ticks_price = [0.53 + (i % 3) * 0.03 for i in range(18)]
                winner = random.choice(["Up", "Down"])
            else:
                scenario = "TREND"
                winner = random.choice(["Up", "Down"])
                ticks_side = [winner] * 18
                ticks_price = [min(0.84, 0.52 + i * 0.018) for i in range(18)]

            up_s, down_s, spent, fills, skips = 0.0, 0.0, 0.0, 0, 0
            for t_i in range(18):
                sec_l = 285 - t_i * 15
                p_cap = round_limit * (0.35 if sec_l > 210 else (0.80 if sec_l > 90 else 1.0))
                if min(up_s, down_s) > spent + 1.0 and spent > 0:
                    break
                if spent >= p_cap - 10:
                    continue
                s = ticks_side[t_i]
                pr = ticks_price[t_i]
                if pr > max_price_cap:
                    continue
                lot = min(float(random.randint(15, 38)), p_cap - spent)
                if random.random() * 100 <= fill_prob:
                    spent += lot
                    fills += 1
                    if s == "Up":
                        up_s += lot / pr
                    else:
                        down_s += lot / pr
                else:
                    skips += 1

            payout = up_s if winner == "Up" else down_s
            net_pnl = payout - spent
            cum_pnl += net_pnl
            sim_rows.append({
                "Раунд": r_idx,
                "Сценарий": scenario,
                "Вложено ($)": round(spent, 2),
                "Исполнено": fills,
                "Пропущено": skips,
                "Чистый PnL ($)": round(net_pnl, 2),
                "Накопительный PnL ($)": round(cum_pnl, 2)
            })

        df_sim = pd.DataFrame(sim_rows)
        st.metric("Итоговый чистый PnL (без фейковых бонусов)", f"{cum_pnl:+.2f}$", f"Винрейт: {(df_sim['Чистый PnL ($)'] >= 0).mean()*100:.0f}%")
        st.dataframe(safe_df(df_sim), use_container_width=True)

with tab3:
    st.subheader("🧬 Справка по публичным сделкам кошелька-ориентира")
    st.info("Загружает публичную историю сделок через Polymarket Data API для оценки средних размеров лотов (не восстанавливает закрытый исходный код).")
    if st.button("🔍 Обновить статистику по кошельку 0x71a7...e56fcf"):
        try:
            r = requests.get(f"{DATA_API_BASE}/trades", params={"user": TARGET_WALLET, "limit": 80}, timeout=5)
            if r.status_code == 200:
                trades = r.json()
                usdc_vals = [float(t.get("size", 0)) * float(t.get("price", 0)) for t in trades if float(t.get("price", 0)) > 0]
                if usdc_vals:
                    state["lot_min"] = max(10, int(np.percentile(usdc_vals, 25)))
                    state["lot_max"] = min(65, max(20, int(np.percentile(usdc_vals, 75))))
                    save_state(state)
                    st.success(f"Обновлены рабочие лоты по 25–75 перцентилю: ${state['lot_min']} – ${state['lot_max']}")
        except Exception as e:
            st.error(f"Ошибка запроса: {e}")
