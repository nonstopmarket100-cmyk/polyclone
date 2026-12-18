import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v26 Stress)", page_icon="⚡", layout="wide")

STATE_FILE = "bot_state_v26.json"
GAMMA_BASE = "https://" + "gamma-api.polymarket.com"
CLOB_BASE = "https://" + "clob.polymarket.com"
COINBASE_URL = "https://" + "api.exchange.coinbase.com/products/BTC-USD/candles"
DATA_API_BASE = "https://" + "data-api.polymarket.com"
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
                data.setdefault("rebates_earned", 0.0)
                data.setdefault("wins", 0)
                data.setdefault("losses", 0)
                data.setdefault("lot_min", 14.0)
                data.setdefault("lot_max", 42.0)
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
        "lot_min": 14.0,
        "lot_max": 42.0,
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

st.title("⚡ Polyclone BTC 5m (v26: Проверенная v25 + Жесткий стресс-тест)")

tab1, tab2, tab3 = st.tabs([
    "🔥 Жесткий стресс-тест (v25 на 15–50 раундов)",
    "📡 Живой симулятор (v25)",
    "🧬 Калибровка кошелька (Data API)"
])

def get_coinbase_btc():
    try:
        r = requests.get(COINBASE_URL, params={"granularity": 60}, timeout=2)
        if r.status_code == 200:
            candles = r.json()
            if candles and len(candles) >= 2:
                last_c = candles[0]
                curr_price = float(last_c[4])
                open_1m = float(last_c[3])
                return curr_price, round(curr_price - open_1m, 2)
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

def get_maker_quote(token_id, fallback_price):
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2)
        if r.status_code == 200:
            book = r.json()
            bids = [float(b["price"]) for b in book.get("bids", []) if 0.05 <= float(b["price"]) <= 0.98]
            asks = [float(a["price"]) for a in book.get("asks", []) if 0.05 <= float(a["price"]) <= 0.99]
            best_bid = max(bids) if bids else max(0.05, fallback_price - 0.01)
            best_ask = min(asks) if asks else min(0.99, fallback_price + 0.01)
            maker_price = round(best_bid + 0.01, 3) if (best_ask - best_bid) >= 0.02 else round(best_bid, 3)
            return max(0.05, min(0.98, maker_price))
    except Exception:
        pass
    return fallback_price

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
        return round_limit * 0.80, "Фаза 2: Разгон (80%)"
    return round_limit, "Фаза 3: Финиш (100%)"

def run_v25_stress_batch(num_rounds, round_limit, max_entry, btc_brake, fill_prob_trend, lot_min, lot_max):
    """Мгновенный жесткий прогон проверенной логики v25 с учетом недобора лимиток и резких разворотов"""
    rng = np.random.default_rng()
    records = []
    total_pnl = 0.0
    total_reb = 0.0
    wins = 0
    losses = 0
    total_orders = 0
    filled_orders = 0

    for r_idx in range(1, num_rounds + 1):
        # Моделируем реалистичный сценарий 5-минутного окна BTC:
        # 55% тренд, 25% боковик с шумом, 20% жесткий V-образный разворот на 4-й минуте
        scenario = rng.choice(["TREND", "CHOP", "REVERSAL"], p=[0.55, 0.25, 0.20])
        true_dir = rng.choice(["Up", "Down"])
        btc_price = 95000.0
        up_p, down_p = 0.50, 0.50
        up_shares, down_shares, spent, round_reb = 0.0, 0.0, 0.0, 0.0
        skips = 0

        for step in range(44):  # тики каждые 6 сек с 294 до 25 сек
            sec_left = 294 - step * 6
            elapsed = 300 - sec_left

            # Генерация движения BTC и стакана по сценарию
            if scenario == "TREND":
                drift = 3.2 if true_dir == "Up" else -3.2
                btc_1m = float(rng.normal(drift, 4.5))
            elif scenario == "CHOP":
                btc_1m = float(rng.normal(0.0, 5.0))
            else:  # REVERSAL: первые 3 минуты идет против true_dir, затем резко разворачивается
                if elapsed < 185:
                    drift = -3.8 if true_dir == "Up" else 3.8
                else:
                    drift = 6.5 if true_dir == "Up" else -6.5
                btc_1m = float(rng.normal(drift, 4.5))

            btc_price += btc_1m * 0.25
            shift = np.clip((btc_price - 95000.0) / 140.0, -0.44, 0.44)
            up_p = round(float(np.clip(0.50 + shift + rng.normal(0, 0.015), 0.06, 0.94)), 3)
            down_p = round(float(np.clip(1.0 - up_p - 0.01, 0.05, 0.94)), 3)

            phase_cap, _ = get_phase_cap(sec_left, round_limit)
            rem = phase_cap - spent
            if rem < 10.0:
                continue

            side, price, phase = None, 0.0, ""
            if elapsed <= 75 and up_shares == 0 and 0.18 <= up_p <= 0.65:
                side, price, phase = "Up", up_p, "MAKER_START"
            elif elapsed <= 75 and down_shares == 0 and 0.18 <= down_p <= 0.65:
                side, price, phase = "Down", down_p, "MAKER_START"
            else:
                total_sh = up_shares + down_shares
                ratio = min(up_shares, down_shares) / total_sh if total_sh > 0 else 0.5
                min_side = "Up" if up_shares < down_shares else "Down"
                min_p = up_p if min_side == "Up" else down_p

                if total_sh > 0 and ratio < 0.28 and 0.08 <= min_p <= 0.28:
                    side, price, phase = min_side, min_p, "MAKER_HEDGE"
                elif sec_left > 35:
                    if up_p > down_p and 0.51 <= up_p <= max_entry and btc_1m >= -btc_brake:
                        side, price, phase = "Up", up_p, "MAKER_PUSH"
                    elif down_p > up_p and 0.51 <= down_p <= max_entry and btc_1m <= btc_brake:
                        side, price, phase = "Down", down_p, "MAKER_PUSH"

            if side:
                total_orders += 1
                # Жесткая проверка исполнения мейкер-ордера:
                # На тренде исполняется с вероятностью fill_prob_trend (недобор),
                # на разворотах/откатах забирается на 100% (adverse selection)
                is_adverse = (scenario == "REVERSAL" and elapsed < 185) or (side != true_dir)
                fill_chance = 1.0 if is_adverse else fill_prob_trend

                if rng.random() <= fill_chance:
                    filled_orders += 1
                    lot = float(rng.integers(int(lot_min), int(lot_max) + 1))
                    actual = min(lot, rem)
                    shares = round(actual / price, 2)
                    reb = round(actual * 0.0018, 3)  # консервативный рибейт 0.18%
                    spent += actual
                    round_reb += reb
                    if side == "Up":
                        up_shares += shares
                    else:
                        down_shares += shares
                else:
                    skips += 1

        payout = up_shares if true_dir == "Up" else down_shares
        pnl = round(payout - spent, 2)
        total_pnl += pnl
        total_reb += round_reb
        if pnl >= 0:
            wins += 1
        else:
            losses += 1

        records.append({
            "round": r_idx,
            "scenario": scenario,
            "winner": true_dir,
            "spent": round(spent, 2),
            "up_sh": round(up_shares, 1),
            "down_sh": round(down_shares, 1),
            "payout": round(payout, 2),
            "pnl": pnl,
            "rebate": round(round_reb, 2),
            "skips": skips
        })

    fill_rate = round((filled_orders / total_orders * 100.0), 1) if total_orders > 0 else 0.0
    return pd.DataFrame(records), round(total_pnl, 2), round(total_reb, 2), wins, losses, fill_rate

with tab1:
    st.markdown("Проверка проверенной логики **v25** (тормоз против BTC, потолок входа `0.80`, 3-фазный бюджет) в жестких условиях: недобор трендовых лимиток + 100% исполнение откатов + 20% резких разворотов.")
    sc1, sc2, sc3, sc4 = st.columns(4)
    n_rounds = sc1.number_input("Кол-во раундов", 10, 100, 20, step=5)
    s_limit = sc2.number_input("Лимит на раунд ($)", 100.0, 2000.0, 250.0, step=50.0)
    s_max_p = sc3.slider("Макс. цена входа", 0.70, 0.88, float(state["max_entry"]))
    s_fill = sc4.slider("Исполнение на тренде (%)", 35, 95, 60) / 100.0

    if st.button("🔥 Запустить жесткий прогон v25", type="primary", use_container_width=True):
        df_res, t_pnl, t_reb, w_cnt, l_cnt, f_rate = run_v25_stress_batch(
            int(n_rounds), s_limit, s_max_p, 6.0, s_fill, state["lot_min"], state["lot_max"]
        )
        net_total = round(t_pnl + t_reb, 2)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Чистый итог (PnL + Rebates)", f"{net_total:+.2f}$", f"PnL: {t_pnl:+.2f}$")
        m2.metric("Винрейт раундов", f"{w_cnt}W / {l_cnt}L", f"{round(w_cnt / n_rounds * 100, 1)}%")
        m3.metric("Исполнение лимиток (Fill Rate)", f"{f_rate}%")
        m4.metric("Начислено рибейтов", f"+${t_reb:.2f}")

        st.dataframe(safe_df(df_res), use_container_width=True)

with tab2:
    c1, c2, c3, c4 = st.columns(4)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 50.0, 5000.0, 250.0, step=50.0, key="live_lim")
    max_entry = c2.slider("Макс. цена лидера", 0.70, 0.88, float(state["max_entry"]), key="live_max")
    btc_brake = c3.number_input("Тормоз против BTC ($)", 2.0, 25.0, 6.0, step=1.0)
    tick_sec = c4.number_input("Интервал тика (сек)", 4, 20, 6)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить живой v25", use_container_width=True):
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
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    closed_bank = state["start_balance"] + state["closed_pnl"] + state["rebates_earned"]
    btc_px, btc_1m = get_coinbase_btc()

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("💰 Итоговый банк", f"${closed_bank:,.2f}", f"{state['closed_pnl'] + state['rebates_earned']:+.2f}$")
    m2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"В раунде: ${sum(p['spent'] for p in state['positions'].values()):.0f}")
    m3.metric("📊 Раунды (+ / -)", f"{state['wins']}W / {state['losses']}L", f"Rebates: +${state['rebates_earned']:.2f}")
    m4.metric("₿ Coinbase BTC/USD", f"${btc_px:,.2f}" if btc_px else "Ожидание...", f"1m: {btc_1m:+.2f}$")

    markets = get_live_btc_5m_markets()
    if markets:
        cur = markets[0]
        sec_l = cur["sec_left"]
        mins, secs = divmod(sec_l, 60)
        cap_now, phase_name = get_phase_cap(sec_l, round_limit)
        st.subheader(f"⏱ {mins:02d}:{secs:02d} — {cur['question']} | {phase_name} (${cap_now:.0f})")
        st.progress(max(0.0, min(1.0, (300 - sec_l) / 300.0)))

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
                    "pnl": round(pnl, 2),
                    "btc_1m": btc_1m
                })
                del state["positions"][pid]

        if markets:
            target = markets[0]
            m_id = target["id"]
            sec_left = target["sec_left"]
            elapsed = 300 - sec_left
            if 25 < sec_left <= 295:
                tokens = target["tokens"]
                up_p = get_maker_quote(tokens[0], target["prices"][0]) if len(tokens) > 0 else target["prices"][0]
                down_p = get_maker_quote(tokens[1], target["prices"][1]) if len(tokens) > 1 else target["prices"][1]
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

                side, price, phase = None, 0.0, ""
                if elapsed <= 75 and pos["up_shares"] == 0 and 0.18 <= up_p <= 0.65:
                    side, price, phase = "Up", up_p, "MAKER_START"
                elif elapsed <= 75 and pos["down_shares"] == 0 and 0.18 <= down_p <= 0.65:
                    side, price, phase = "Down", down_p, "MAKER_START"
                else:
                    total_sh = pos["up_shares"] + pos["down_shares"]
                    ratio = min(pos["up_shares"], pos["down_shares"]) / total_sh if total_sh > 0 else 0.5
                    min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
                    min_p = up_p if min_side == "Up" else down_p
                    if total_sh > 0 and ratio < 0.28 and 0.08 <= min_p <= 0.28:
                        side, price, phase = min_side, min_p, "MAKER_HEDGE"
                    elif sec_left > 35:
                        if up_p > down_p and 0.51 <= up_p <= max_entry and btc_1m >= -btc_brake:
                            side, price, phase = "Up", up_p, "MAKER_PUSH"
                        elif down_p > up_p and 0.51 <= down_p <= max_entry and btc_1m <= btc_brake:
                            side, price, phase = "Down", down_p, "MAKER_PUSH"

                if side and rem_limit >= 10.0 and state["balance"] >= 10.0:
                    lot = float(random.randint(int(state["lot_min"]), int(state["lot_max"])))
                    actual_usdc = min(lot, rem_limit, state["balance"])
                    shares = round(actual_usdc / price, 2)
                    reb = round(actual_usdc * 0.0025, 3)
                    state["balance"] -= actual_usdc
                    state["rebates_earned"] += reb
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
                        "pnl": f"+{reb:.3f} rew",
                        "btc_1m": btc_1m
                    })
        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab3:
    st.subheader(f"Прямая выгрузка сделок кошелька {TARGET_WALLET}")
    if st.button("🔍 Обновить параметры с Polymarket Data API", use_container_width=True):
        try:
            r = requests.get(f"{DATA_API_BASE}/trades", params={"user": TARGET_WALLET, "limit": 200}, timeout=8)
            if r.status_code == 200:
                trades = r.json()
                if trades:
                    df_t = pd.DataFrame(trades)
                    df_t["usdc"] = pd.to_numeric(df_t.get("size", 0), errors="coerce") * pd.to_numeric(df_t.get("price", 0), errors="coerce")
                    valid = df_t[df_t["usdc"] >= 3.0]
                    if not valid.empty:
                        state["lot_min"] = max(8.0, round(float(valid["usdc"].quantile(0.20)), 0))
                        state["lot_max"] = min(65.0, round(float(valid["usdc"].quantile(0.75)), 0))
                        save_state(state)
                        st.success(f"Калибровано: лот ${state['lot_min']:.0f} – ${state['lot_max']:.0f}")
                    st.dataframe(safe_df(df_t.head(30)), use_container_width=True)
        except Exception as e:
            st.error(f"Ошибка API: {e}")
