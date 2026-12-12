import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v13 Real Book)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v13.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"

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
        "realized_pnl": 0.0,
        "total_fees": 0.0,
        "skipped_orders": 0,
        "wins": 0,
        "losses": 0,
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

st.title("₿ Polyclone: Жесткий симулятор реального стакана CLOB (v13)")

tab1, tab2 = st.tabs(["⚡ Реальный стакан BTC 5m", "🔍 Анализатор логов Polygonscan (CSV)"])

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

def get_orderbook_asks(token_id):
    """Загружает реальный стакан заявок на продажу (asks) от дешевых к дорогим"""
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2)
        if r.status_code == 200:
            raw_asks = r.json().get("asks", [])
            levels = []
            for a in raw_asks:
                p = float(a.get("price", 0))
                s = float(a.get("size", 0))
                if 0.05 <= p <= 0.99 and s > 0:
                    levels.append((p, s))
            levels.sort(key=lambda x: x[0])
            return levels
    except Exception:
        pass
    return []

def simulate_real_fill(asks, budget_usdc, max_slippage=0.04, fee_rate=0.002):
    """
    Выкупает реальные уровни стакана CLOB по порядку (как ордер FOK/FAK).
    Учитывает объем на каждом уровне, проскальзывание и комиссию 0.2%.
    """
    if not asks:
        return None

    best_price = asks[0][0]
    remaining_usdc = budget_usdc
    total_shares = 0.0
    spent_usdc = 0.0

    for price, avail_shares in asks:
        # Отказ от исполнения, если стакан проскальзывает сильнее max_slippage
        if price > best_price + max_slippage:
            break
        level_cost = price * avail_shares
        if remaining_usdc >= level_cost:
            total_shares += avail_shares
            spent_usdc += level_cost
            remaining_usdc -= level_cost
        else:
            partial_shares = remaining_usdc / price
            total_shares += partial_shares
            spent_usdc += remaining_usdc
            remaining_usdc = 0.0
            break

    if spent_usdc < 5.0 or total_shares <= 0:
        return None

    fee = round(spent_usdc * fee_rate, 4)
    total_cost = round(spent_usdc + fee, 2)
    avg_price = round(spent_usdc / total_shares, 4)
    slippage = round(avg_price - best_price, 4)

    return {
        "spent_with_fee": total_cost,
        "fee": fee,
        "shares": round(total_shares, 2),
        "avg_price": avg_price,
        "best_price": best_price,
        "slippage": slippage
    }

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

def calc_dynamic_order(phase, price):
    if phase == "START":
        return float(random.choice([10, 15, 20, 25]))
    if phase == "HEDGE":
        return float(random.choice([15, 20, 25, 30]))
    if phase == "FINISH":
        return float(random.choice([100, 120, 150]))
    if price >= 0.75:
        return float(random.choice([50, 60]))
    return float(random.choice([30, 40, 50]))

def process_trading_tick(round_limit, hedge_ratio, finish_g, max_slippage, markets):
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
            state["realized_pnl"] = state.get("realized_pnl", 0.0) + pnl
            if pnl >= 0:
                state["wins"] = state.get("wins", 0) + 1
            else:
                state["losses"] = state.get("losses", 0) + 1

            state["history"].insert(0, {
                "time": now_str,
                "market": pos["question"][:30],
                "action": f"REDEEM ({real_win})",
                "usdc": round(payout, 2),
                "avg_price": 1.0,
                "slippage": 0.0,
                "pnl": round(pnl, 2)
            })
            del state["positions"][pid]

    if not markets:
        return

    target = markets[0]
    m_id = target["id"]
    sec_left = target["sec_left"]

    if sec_left <= 9:
        return

    tokens = target["tokens"]
    if len(tokens) < 2:
        return

    # Читаем ТОЛЬКО реальные стаканы CLOB (никаких подстановок идеальных цен!)
    up_asks = get_orderbook_asks(tokens[0])
    down_asks = get_orderbook_asks(tokens[1])

    if not up_asks or not down_asks:
        state["skipped_orders"] = state.get("skipped_orders", 0) + 1
        return

    up_p = up_asks[0][0]
    down_p = down_asks[0][0]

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

    if up_p >= finish_g:
        side, price, phase, target_asks = "Up", up_p, "FINISH", up_asks
    elif down_p >= finish_g:
        side, price, phase, target_asks = "Down", down_p, "FINISH", down_asks
    elif pos["up_shares"] == 0:
        side, price, phase, target_asks = "Up", up_p, "START", up_asks
    elif pos["down_shares"] == 0:
        side, price, phase, target_asks = "Down", down_p, "START", down_asks
    else:
        total = pos["up_shares"] + pos["down_shares"]
        ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_price = up_p if min_side == "Up" else down_p

        if ratio < hedge_ratio and 0.08 <= min_price <= 0.42:
            side = min_side
            price = min_price
            phase = "HEDGE"
            target_asks = up_asks if side == "Up" else down_asks
        else:
            side = "Up" if up_p > down_p else "Down"
            price = up_p if side == "Up" else down_p
            phase = "LEADER"
            target_asks = up_asks if side == "Up" else down_asks

    order_usdc = calc_dynamic_order(phase, price)
    max_allowed = round_limit if phase == "FINISH" else round_limit * 0.85
    rem_limit = max_allowed - pos["spent"]

    if rem_limit < 10.0 or state["balance"] < 10.0:
        return

    budget = min(order_usdc, rem_limit, state["balance"] * 0.99)
    fill = simulate_real_fill(target_asks, budget, max_slippage=max_slippage, fee_rate=0.002)

    if fill is None or state["balance"] < fill["spent_with_fee"]:
        state["skipped_orders"] = state.get("skipped_orders", 0) + 1
        return

    state["balance"] -= fill["spent_with_fee"]
    state["total_fees"] = state.get("total_fees", 0.0) + fill["fee"]
    pos["spent"] += fill["spent_with_fee"]

    if side == "Up":
        pos["up_shares"] += fill["shares"]
    else:
        pos["down_shares"] += fill["shares"]

    state["history"].insert(0, {
        "time": now_str,
        "market": target["question"][:30],
        "action": f"{phase} {side}",
        "usdc": fill["spent_with_fee"],
        "avg_price": fill["avg_price"],
        "slippage": fill["slippage"],
        "pnl": 0.0
    })

with tab1:
    markets = get_live_btc_5m_markets()
    start_bal = state.get("start_balance", 5000.0)
    realized_pnl = state.get("realized_pnl", 0.0)
    closed_bank = start_bal + realized_pnl
    wins = state.get("wins", 0)
    losses = state.get("losses", 0)
    total_fees = state.get("total_fees", 0.0)
    skipped = state.get("skipped_orders", 0)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("💰 Итоговый банк (закрытые)", f"${closed_bank:,.2f}", f"{realized_pnl:+.2f}$")
    m2.metric("💵 Свободно сейчас", f"${state['balance']:,.2f}", f"Комиссии: -${total_fees:.2f}")

    if markets:
        sec = markets[0]["sec_left"]
        mins, secs = divmod(sec, 60)
        m3.metric("⏱ Таймер раунда", f"{mins:02d}:{secs:02d}", f"Осталось {sec} сек")
    else:
        m3.metric("⏱ Таймер раунда", "--:--", "Ожидание окна")

    m4.metric("📊 Раунды (+ / -)", f"{wins}W / {losses}L", f"Пропусков стакана: {skipped}")

    if markets:
        sec = markets[0]["sec_left"]
        elapsed = max(0, min(300, 300 - sec))
        st.progress(elapsed / 300.0, text=f"Прогресс текущего 5m окна: {elapsed} из 300 сек ({markets[0]['question']})")

    st.divider()

    c1, c2, c3, c4, c5 = st.columns(5)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 200.0, 10000.0, 2000.0, step=100.0)
    tick_sec = c2.number_input("Интервал тика (сек)", 3, 30, 6)
    hedge_ratio = c3.slider("Порог хеджа", 0.10, 0.50, 0.35)
    finish_g = c4.slider("Добивание (FINISH)", 0.85, 0.99, 0.94)
    max_slippage = c5.slider("Макс. проскальзывание", 0.01, 0.10, 0.04, step=0.01)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить жесткий тест", use_container_width=True):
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
        state["realized_pnl"] = 0.0
        state["total_fees"] = 0.0
        state["skipped_orders"] = 0
        state["wins"] = 0
        state["losses"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    if markets:
        st.subheader("📡 Текущий 5-минутный раунд BTC")
        df_m = pd.DataFrame(markets)[["question", "prices", "sec_left"]]
        df_m.columns = ["Рынок", "Индикатив [Up, Down]", "Осталось сек"]
        st.dataframe(safe_df(df_m), use_container_width=True)
    else:
        st.warning("Ожидание ответа от Gamma API по рынку BTC 5m...")

    if state["positions"]:
        st.subheader("📊 Позиции в работе")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал реального исполнения стакана CLOB")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:50])), use_container_width=True)

    if state["running"]:
        process_trading_tick(round_limit, hedge_ratio, finish_g, max_slippage, markets)
        save_state(state)
        time.sleep(tick_sec)
        st.rerun()

with tab2:
    st.subheader("Диагностика и разбор файлов Polygonscan (USDC + ERC-1155)")
    f1 = st.file_uploader("1️⃣ Файл USDC (ERC-20)", type=["csv"])
    f2 = st.file_uploader("2️⃣ Файл долей Yes/No (ERC-1155)", type=["csv"])

    if f1 is not None:
        df1 = pd.read_csv(f1)
        st.markdown(f"### 📁 Анализ: Файл 1 (USDC) ({len(df1)} строк)")
        date_col = next((c for c in df1.columns if "Date" in c or "Time" in c), None)
        val_col = next((c for c in df1.columns if "Value" in c or "Quantity" in c), None)

        if date_col:
            df1["_dt"] = pd.to_datetime(df1[date_col], errors="coerce")
            df1 = df1.dropna(subset=["_dt"]).sort_values("_dt")
            st.write(f"Период дат: от **{df1['_dt'].min()}** до **{df1['_dt'].max()}**")
            diffs = df1["_dt"].diff().dt.total_seconds().dropna()
            round_diffs = diffs[diffs <= 120]
            if not round_diffs.empty:
                st.write(f"⏱ Интервал между сделками внутри раунда: медиана **{round_diffs.median():.1f} сек**, среднее **{round_diffs.mean():.1f} сек**")

        if val_col:
            clean_vals = df1[val_col].astype(str).str.replace(",", "").str.strip()
            num_vals = pd.to_numeric(clean_vals, errors="coerce").dropna()
            usd_vals = (num_vals / 1e6).round(2) if num_vals.median() > 10000 else num_vals.round(2)
            top_orders = usd_vals.value_counts().head(10).reset_index()
            top_orders.columns = ["Размер ордера ($)", "Кол-во раз"]
            st.dataframe(safe_df(top_orders), use_container_width=True)

    if f2 is not None:
        df2 = pd.read_csv(f2)
        st.markdown(f"### 🎟 Анализ: Файл 2 (ERC-1155 Доли) ({len(df2)} строк)")
        st.dataframe(safe_df(df2.head(30)), use_container_width=True)
