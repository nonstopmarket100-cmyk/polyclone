import streamlit as st
import pandas as pd
import requests
import time
import os
from datetime import datetime, timezone

st.set_page_config(page_title="Polymarket Bot Clone (0xeebde7)", layout="wide")
st.title("🤖 Клон бота 0xeebde7 (5m Up/Down Strategy)")

GAMMA_API = "https://polymarket.com"
CLOB_API = "https://polymarket.com"
TRADES_FILE = "clone_sim_trades.csv"

# --- НАСТРОЙКИ В ИНТЕРФЕЙСЕ ---
col1, col2, col3, col4 = st.columns(4)
start_balance = col1.number_input("Стартовый депозит ($)", min_value=10.0, value=300.0, step=50.0)
scale = col2.number_input("Масштаб от оригинала (1.0 = $3000)", min_value=0.01, max_value=5.0, value=0.10, step=0.05)
use_maker = col3.checkbox("Режим Maker (0% комиссии, как у оригинала)", value=True)
auto_run = col4.toggle("🟢 Запустить бота в реальном времени", value=False)

# Точные параметры, вытащенные из CSV оригинала (0xeebde7...ba30)
BASE_LOT = round(60.0 * scale, 2)
STOP_BEFORE_END = 45       # оригинал прекращает покупки за ~45-50 сек до финала
REDEEM_DELAY = 38          # оригинал забирает выплату через 36-40 сек после конца
TAKER_FEE = 0.0 if use_maker else 0.015

# Точная 5-уровневая сетка добора оригинала (цена -> кол-во долей)
FINISH_LADDER = [
    (0.94, round(222.0 * scale, 2)),
    (0.95, round(263.0 * scale, 2)),
    (0.97, round(430.0 * scale, 2)),
    (0.98, round(638.0 * scale, 2)),
    (0.99, round(1263.0 * scale, 2)),
]

# Инициализация состояния
if "balance" not in st.session_state:
    st.session_state.balance = start_balance
if "positions" not in st.session_state:
    st.session_state.positions = {}  # {condition_id: {"yes": 0, "no": 0, "cost": 0, "ladder_done": set(), "end_ts": 0, "title": "", "tokens": []}}
if "logs" not in st.session_state:
    st.session_state.logs = []

def log_event(msg):
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    st.session_state.logs.insert(0, f"[{ts} UTC] {msg}")
    st.session_state.logs = st.session_state.logs[:100]

def get_active_5m_markets():
    try:
        url = f"{GAMMA_API}/markets?active=true&closed=false&limit=50"
        r = requests.get(url, timeout=5).json()
        markets = []
        now_ts = time.time()
        for m in r:
            q = (m.get("question") or "").lower()
            if ("5m" in q or "5-minute" in q or "up or down" in q) and m.get("endDate"):
                end_dt = datetime.fromisoformat(m["endDate"].replace("Z", "+00:00"))
                end_ts = end_dt.timestamp()
                start_ts = end_ts - 300
                if start_ts <= now_ts <= end_ts + 60:
                    tokens = eval(m["clobTokenIds"]) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds", [])
                    if len(tokens) == 2:
                        markets.append({
                            "cid": m["conditionId"],
                            "title": m["question"],
                            "start_ts": start_ts,
                            "end_ts": end_ts,
                            "tokens": tokens
                        })
        return markets
    except Exception as e:
        return []

def get_orderbook_price(token_id, is_maker=True):
    try:
        book = requests.get(f"{CLOB_API}/book?token_id={token_id}", timeout=3).json()
        if is_maker and book.get("bids"):
            return float(book["bids"][0]["price"])
        elif book.get("asks"):
            return float(book["asks"][0]["price"])
    except:
        pass
    return None

def execute_buy(pos, side_idx, shares, price, phase):
    cost = round(shares * price * (1 + TAKER_FEE), 4)
    if st.session_state.balance < cost or shares <= 0:
        return False
    st.session_state.balance = round(st.session_state.balance - cost, 4)
    key = "yes" if side_idx == 0 else "no"
    pos[key] = round(pos[key] + shares, 4)
    pos["cost"] = round(pos["cost"] + cost, 4)
    log_event(f"✅ {phase} | {pos['title'][:28]}... | Исход {side_idx+1} | {shares} шт @ ${price:.4f} (-${cost:.2f})")
    
    row = pd.DataFrame([{
        "time_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "market": pos["title"],
        "phase": phase,
        "outcome": side_idx + 1,
        "shares": shares,
        "price": price,
        "cost_usdc": cost
    }])
    row.to_csv(TRADES_FILE, mode="a", header=not os.path.exists(TRADES_FILE), index=False)
    return True

def run_bot_step():
    now_ts = time.time()
    markets = get_active_5m_markets()
    
    for m in markets:
        cid = m["cid"]
        if cid not in st.session_state.positions:
            st.session_state.positions[cid] = {
                "yes": 0.0, "no": 0.0, "cost": 0.0,
                "ladder_done": set(), "end_ts": m["end_ts"],
                "title": m["title"], "tokens": m["tokens"], "redeemed": False
            }
        pos = st.session_state.positions[cid]
        elapsed = now_ts - m["start_ts"]
        remaining = m["end_ts"] - now_ts

        # Если раунд идет и до конца больше 45 секунд
        if 0 <= elapsed and remaining > STOP_BEFORE_END:
            p0 = get_orderbook_price(m["tokens"][0], use_maker)
            p1 = get_orderbook_price(m["tokens"][1], use_maker)
            if not p0 or not p1:
                continue

            # Определяем лидера и аутсайдера
            leader_idx, leader_p = (0, p0) if p0 >= p1 else (1, p1)
            hedge_idx, hedge_p = (1, p1) if p0 >= p1 else (0, p0)

            # ФАЗА 1: Старт раунда (0–60 сек) — набираем обе стороны около 0.50
            if elapsed <= 60:
                if pos["yes"] < BASE_LOT and 0.45 <= p0 <= 0.58:
                    execute_buy(pos, 0, BASE_LOT, p0, "START_BOTH")
                if pos["no"] < BASE_LOT and 0.45 <= p1 <= 0.58:
                    execute_buy(pos, 1, BASE_LOT, p1, "START_BOTH")

            # ФАЗА 2: Середина раунда — докупаем только лидера (0.60 - 0.90)
            elif 0.60 <= leader_p <= 0.90:
                leader_shares = pos["yes"] if leader_idx == 0 else pos["no"]
                if leader_shares < BASE_LOT * 4:
                    execute_buy(pos, leader_idx, BASE_LOT, leader_p, "LEADER_PUSH")

            # ФАЗА 3: Агрессивная сетка добора (0.94 -> 0.99)
            if leader_p >= 0.94:
                for lvl_price, lvl_shares in FINISH_LADDER:
                    if leader_p >= lvl_price and lvl_price not in pos["ladder_done"]:
                        if execute_buy(pos, leader_idx, lvl_shares, leader_p, f"LADDER_{lvl_price}"):
                            pos["ladder_done"].add(lvl_price)

    # Проверка выплат (REDEEM) через 38 сек после окончания раунда
    for cid, pos in list(st.session_state.positions.items()):
        if not pos["redeemed"] and now_ts >= pos["end_ts"] + REDEEM_DELAY:
            try:
                res = requests.get(f"{GAMMA_API}/markets?condition_ids={cid}", timeout=5).json()
                if res and res[0].get("closed"):
                    prices = eval(res[0]["outcomePrices"]) if isinstance(res[0]["outcomePrices"], str) else res[0]["outcomePrices"]
                    win_shares = pos["yes"] if float(prices[0]) > 0.9 else pos["no"]
                    payout = round(win_shares * 1.0, 4)
                    pnl = round(payout - pos["cost"], 4)
                    st.session_state.balance = round(st.session_state.balance + payout, 4)
                    pos["redeemed"] = True
                    log_event(f"💰 REDEEM | {pos['title'][:28]}... | Выплата: +${payout:.2f} | Чистый PnL: ${pnl:+.2f}")
            except:
                pass

# --- ПАНЕЛЬ МОНИТОРИНГА ---
m1, m2, m3 = st.columns(3)
m1.metric("Текущий баланс ($)", f"${st.session_state.balance:.2f}", f"{st.session_state.balance - start_balance:+.2f}$")
m2.metric("Базовый лот (долей)", f"{BASE_LOT}")
m3.metric("Макс. добор на 0.99", f"{FINISH_LADDER[-1][1]} долей")

st.subheader("📜 Лог работы клона")
if st.session_state.logs:
    st.code("\n".join(st.session_state.logs))
else:
    st.info("Включите переключатель «🟢 Запустить бота в реальном времени» выше, чтобы начать торговлю на виртуальном балансе.")

if os.path.exists(TRADES_FILE):
    st.subheader("📊 История сделок симулятора")
    df_trades = pd.read_csv(TRADES_FILE)
    st.dataframe(df_trades.tail(20), use_container_width=True)

if auto_run:
    run_bot_step()
    time.sleep(3)
    st.rerun()
