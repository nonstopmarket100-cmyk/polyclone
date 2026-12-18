import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v26 Final)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v26.json"
GAMMA_BASE = "https://" + "gamma-api.polymarket.com"
CLOB_BASE = "https://" + "clob.polymarket.com"
DATA_BASE = "https://" + "data-api.polymarket.com"
COINBASE_CANDLES = "https://" + "api.exchange.coinbase.com/products/BTC-USD/candles"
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
                data.setdefault("rebates", 0.0)
                data.setdefault("closed_pnl", 0.0)
                data.setdefault("wins", 0)
                data.setdefault("losses", 0)
                data.setdefault("lot_choices", [14, 18, 22, 26, 32, 38, 42])
                data.setdefault("max_entry", 0.80)
                return data
        except Exception:
            pass
    return {
        "balance": 5000.0,
        "start_balance": 5000.0,
        "closed_pnl": 0.0,
        "rebates": 0.0,
        "wins": 0,
        "losses": 0,
        "positions": {},
        "history": [],
        "running": False,
        "lot_choices": [14, 18, 22, 26, 32, 38, 42],
        "max_entry": 0.80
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

def get_coinbase_btc():
    try:
        r = requests.get(COINBASE_CANDLES, params={"granularity": 60}, timeout=2)
        if r.status_code == 200:
            candles = r.json()
            if isinstance(candles, list) and len(candles) >= 2:
                curr = candles[0]
                prev = candles[1]
                curr_close = float(curr[4])
                curr_open = float(curr[3])
                prev_open = float(prev[3])
                return curr_close, round(curr_close - curr_open, 2), round(curr_close - prev_open, 2)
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
            if bids and asks:
                best_bid = max(bids)
                best_ask = min(asks)
                if best_ask - best_bid >= 0.02:
                    return round(best_bid + 0.01, 3), True
                return round(best_bid, 3), True
            elif asks:
                best_ask = min(asks)
                if best_ask <= fallback_price + 0.12:
                    return round(max(0.05, best_ask - 0.01), 3), True
    except Exception:
        pass
    return fallback_price, False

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

def decide_v25_step(sec_left, up_p, down_p, pos, round_limit, max_entry, btc_1m, btc_brake, lot_choices):
    if sec_left <= 25:
        return None, 0.0, 0.0, ""
    if not (0.05 <= up_p <= 0.99 and 0.05 <= down_p <= 0.99):
        return None, 0.0, 0.0, ""

    elapsed = 300 - sec_left
    if elapsed < 90:
        phase_cap = round_limit * 0.35
    elif elapsed < 210:
        phase_cap = round_limit * 0.80
    else:
        phase_cap = round_limit * 1.00

    rem_limit = phase_cap - pos["spent"]
    if rem_limit < 8.0:
        return None, 0.0, 0.0, ""

    side = None
    price = 0.0
    phase = ""

    if pos["up_shares"] == 0 and sec_left > 75 and 0.15 <= up_p <= 0.65:
        side, price, phase = "Up", up_p, "MAKER_START"
    elif pos["down_shares"] == 0 and sec_left > 75 and 0.15 <= down_p <= 0.65:
        side, price, phase = "Down", down_p, "MAKER_START"
    else:
        total = pos["up_shares"] + pos["down_shares"]
        ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0.0
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_price = up_p if min_side == "Up" else down_p

        if ratio < 0.25 and 0.08 <= min_price <= 0.26:
            side, price, phase = min_side, min_price, "MAKER_HEDGE"
        elif sec_left > 35:
            if up_p >= down_p and 0.51 <= up_p <= max_entry and btc_1m >= -btc_brake:
                side, price, phase = "Up", up_p, "MAKER_PUSH"
            elif down_p > up_p and 0.51 <= down_p <= max_entry and btc_1m <= btc_brake:
                side, price, phase = "Down", down_p, "MAKER_PUSH"

    if not side:
        return None, 0.0, 0.0, ""

    raw_lot = float(random.choice(lot_choices))
    if phase == "MAKER_HEDGE":
        raw_lot = min(raw_lot, 25.0)
    actual_usdc = min(raw_lot, rem_limit)
    return side, price, actual_usdc, phase

def run_stress_simulation(num_rounds, round_limit, max_entry, btc_brake, fill_prob, rev_prob, lot_choices):
    rows = []
    cum_pnl = 0.0
    cum_reb = 0.0
    wins = 0
    for r_idx in range(1, num_rounds + 1):
        roll = random.random()
        if roll < rev_prob:
            scenario = "REVERSAL"
        elif roll < rev_prob + 0.20:
            scenario = "CHOP"
        else:
            scenario = "TREND"

        winner = random.choice(["Up", "Down"])
        pos = {"up_shares": 0.0, "down_shares": 0.0, "spent": 0.0}
        skips = 0
        fills = 0
        rebates = 0.0

        for sec_left in range(294, 24, -6):
            progress = (300 - sec_left) / 300.0
            if scenario == "TREND":
                lead_p = min(0.88, round(0.51 + progress * 0.36 + random.uniform(-0.02, 0.02), 3))
                btc_1m = random.uniform(4.0, 18.0) if winner == "Up" else random.uniform(-18.0, -4.0)
            elif scenario == "CHOP":
                lead_p = round(0.50 + random.uniform(-0.08, 0.08), 3)
                btc_1m = random.uniform(-5.5, 5.5)
            else:
                if progress < 0.72:
                    fake_up = winner == "Down"
                    lead_p = min(0.84, round(0.52 + progress * 0.35, 3))
                    btc_1m = random.uniform(5.0, 15.0) if fake_up else random.uniform(-15.0, -5.0)
                else:
                    lead_p = min(0.86, round(0.55 + (progress - 0.72) * 1.1, 3))
                    btc_1m = random.uniform(12.0, 25.0) if winner == "Up" else random.uniform(-25.0, -12.0)

            if scenario == "REVERSAL" and progress < 0.72:
                curr_leader = "Down" if winner == "Up" else "Up"
            else:
                curr_leader = winner

            up_p = lead_p if curr_leader == "Up" else round(max(0.06, 1.0 - lead_p - 0.01), 3)
            down_p = lead_p if curr_leader == "Down" else round(max(0.06, 1.0 - lead_p - 0.01), 3)

            side, price, usdc, phase = decide_v25_step(
                sec_left, up_p, down_p, pos, round_limit, max_entry, btc_1m, btc_brake, lot_choices
            )
            if side and usdc >= 8.0:
                is_against = (side != winner)
                prob = 1.0 if is_against else fill_prob
                if random.random() <= prob:
                    shares = round(usdc / price, 2)
                    pos["spent"] += usdc
                    if side == "Up":
                        pos["up_shares"] += shares
                    else:
                        pos["down_shares"] += shares
                    reb = round(usdc * 0.0025, 3)
                    rebates += reb
                    fills += 1
                else:
                    skips += 1

        payout = pos["up_shares"] if winner == "Up" else pos["down_shares"]
        pnl = round(payout - pos["spent"], 2)
        cum_pnl = round(cum_pnl + pnl, 2)
        cum_reb = round(cum_reb + rebates, 2)
        if pnl + rebates >= 0:
            wins += 1
        rows.append({
            "round": r_idx,
            "scenario": scenario,
            "winner": winner,
            "spent": round(pos["spent"], 2),
            "payout": round(payout, 2),
            "pnl": pnl,
            "rebates": round(rebates, 2),
            "fills": fills,
            "skips": skips,
            "cum_total": round(cum_pnl + cum_reb, 2)
        })
    return pd.DataFrame(rows), cum_pnl, cum_reb, wins

st.title("₿ Polyclone: Финальная сборка v26 (Стресс-тест + Живой симулятор)")

tab1, tab2, tab3 = st.tabs([
    "📡 Живой симулятор v25 (CLOB + Coinbase)",
    "🔥 Жесткий стресс-тест (20–100 раундов)",
    "🧬 Авто-калибровка кошелька (Data API)"
])

with tab1:
    c1, c2, c3, c4 = st.columns(4)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 50.0, 5000.0, 250.0, step=25.0)
    max_entry = c2.slider("Макс. цена входа (Лидер)", 0.65, 0.90, float(state.get("max_entry", 0.80)), 0.01)
    btc_brake = c3.number_input("Тормоз против BTC ($/1м)", 2.0, 25.0, 6.0, step=1.0)
    tick_sec = c4.number_input("Интервал тика (сек)", 3, 20, 6)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить живой v26", use_container_width=True):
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
        state["rebates"] = 0.0
        state["wins"] = 0
        state["losses"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    btc_price, btc_1m, btc_2m = get_coinbase_btc()
    start_bal = state.get("start_balance", 5000.0)
    closed_pnl = state.get("closed_pnl", 0.0)
    rebates_total = state.get("rebates", 0.0)
    final_bank = start_bal + closed_pnl + rebates_total
    in_work = sum(p.get("spent", 0.0) for p in state["positions"].values())

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("💰 Итоговый банк (после закрытых)", f"${final_bank:,.2f}", f"{closed_pnl + rebates_total:+.2f}$")
    m2.metric("💵 Свободно на счету", f"${state['balance']:,.2f}", f"В раунде: -${in_work:,.2f}")
    m3.metric("🏆 Раунды / Награды", f"{state.get('wins', 0)}W / {state.get('losses', 0)}L", f"+${rebates_total:.2f} reb")
    if btc_price:
        m4.metric("₿ Coinbase BTC/USD", f"${btc_price:,.2f}", f"1m: {btc_1m:+.2f}$")
    else:
        m4.metric("₿ Coinbase BTC/USD", "Резерв CLOB", "OK")

    markets = get_live_btc_5m_markets()
    if markets:
        cur_m = markets[0]
        sec_left = cur_m["sec_left"]
        elapsed = 300 - sec_left
        mins, secs = divmod(max(0, sec_left), 60)
        if elapsed < 90:
            phase_txt = f"Фаза 1: Старт (35%) (${round_limit * 0.35:.0f})"
        elif elapsed < 210:
            phase_txt = f"Фаза 2: Набор (80%) (${round_limit * 0.80:.0f})"
        else:
            phase_txt = f"Фаза 3: Финиш (100%) (${round_limit:.0f})"

        st.subheader(f"⏱ Таймер раунда: {mins:02d}:{secs:02d} — {cur_m['question']} | {phase_txt}")
        st.progress(min(1.0, max(0.0, elapsed / 300.0)))

    if state["positions"]:
        st.subheader("📊 Позиции в работе")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал ордеров, ребейтов и выплат")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:60])), use_container_width=True)

    if state["running"]:
        now_ts = time.time()
        now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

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
                state["closed_pnl"] = state.get("closed_pnl", 0.0) + pnl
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
                    "btc_1m": btc_1m
                })
                del state["positions"][pid]

        if markets:
            target = markets[0]
            m_id = target["id"]
            sec_left = target["sec_left"]
            tokens = target["tokens"]

            up_p, _ = get_maker_quote(tokens[0], target["prices"][0]) if len(tokens) > 0 else (target["prices"][0], False)
            down_p, _ = get_maker_quote(tokens[1], target["prices"][1]) if len(tokens) > 1 else (target["prices"][1], False)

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

            side, price, order_usdc, phase = decide_v25_step(
                sec_left, up_p, down_p, pos, round_limit, max_entry, btc_1m, btc_brake, state["lot_choices"]
            )
            if side and order_usdc >= 8.0 and state["balance"] >= 8.0:
                actual_usdc = min(order_usdc, state["balance"])
                shares = round(actual_usdc / price, 2)
                rebate = round(actual_usdc * 0.003, 3)

                state["balance"] -= actual_usdc
                state["rebates"] = state.get("rebates", 0.0) + rebate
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
                    "pnl": round(rebate, 3),
                    "btc_1m": btc_1m
                })

        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("🔥 Мгновенный жесткий прогон логики v25 (с пропусками стакана и разворотами)")
    sc1, sc2, sc3, sc4 = st.columns(4)
    n_rounds = sc1.number_input("Кол-во раундов", 10, 100, 20, step=5)
    fill_prob = sc2.slider("Исполнение трендовых заявок", 0.30, 0.90, 0.60, 0.05)
    rev_prob = sc3.slider("Доля резких разворотов", 0.05, 0.40, 0.15, 0.05)
    stress_limit = sc4.number_input("Бюджет раунда ($)", 50.0, 2000.0, 250.0, step=50.0)

    if st.button("🔥 Запустить жесткий прогон v25", use_container_width=True):
        df_res, c_pnl, c_reb, w_cnt = run_stress_simulation(
            int(n_rounds), stress_limit, 0.80, 6.0, fill_prob, rev_prob, state["lot_choices"]
        )
        sm1, sm2, sm3, sm4 = st.columns(4)
        sm1.metric("Итоговый результат", f"{c_pnl + c_reb:+.2f}$", f"Торговля: {c_pnl:+.2f}$")
        sm2.metric("Мейкер-награды", f"+{c_reb:.2f}$")
        sm3.metric("Винрейт", f"{w_cnt}W / {int(n_rounds) - w_cnt}L", f"{round(w_cnt / n_rounds * 100, 1)}%")
        sm4.metric("Среднее за раунд", f"{(c_pnl + c_reb) / n_rounds:+.2f}$")
        st.dataframe(safe_df(df_res), use_container_width=True)

with tab3:
    st.subheader("🧬 Авто-извлечение формулы кошелька (Polymarket Data API)")
    wallet_addr = st.text_input("Адрес кошелька Polymarket", TARGET_WALLET)
    if st.button("🔍 Выгрузить сделки и обновить формулу", use_container_width=True):
        try:
            r = requests.get(f"{DATA_BASE}/trades", params={"user": wallet_addr, "limit": 200}, timeout=6)
            if r.status_code == 200:
                trades = r.json()
                if trades and isinstance(trades, list):
                    df_t = pd.DataFrame(trades)
                    usdc_vals = []
                    prices = []
                    for _, row in df_t.iterrows():
                        sz = float(row.get("size", 0))
                        pr = float(row.get("price", 0))
                        if sz > 0 and 0.05 <= pr <= 0.99:
                            usdc_vals.append(round(sz * pr, 2))
                            prices.append(pr)
                    if usdc_vals:
                        q25, q50, q75 = np.percentile(usdc_vals, [25, 50, 75])
                        new_lots = sorted(list(set([max(10, int(round(x))) for x in [q25*0.8, q25, q50, q75, q75*1.1]])))
                        state["lot_choices"] = new_lots
                        save_state(state)
                        st.success(f"Формула обновлена по {len(usdc_vals)} сделкам! Новые лоты: {new_lots}")
                else:
                    st.warning("Сделки по адресу не найдены.")
        except Exception as e:
            st.error(f"Ошибка запроса: {e}")
