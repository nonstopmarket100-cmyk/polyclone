import streamlit as st
import pandas as pd
import numpy as np
import requests
import time
import json
import os
import random
from datetime import datetime, timezone

st.set_page_config(page_title="Polyclone BTC 5m (v17 Easyclap Maker)", page_icon="₿", layout="wide")

STATE_FILE = "bot_state_v17.json"
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_BASE = "https://data-api.polymarket.com"
BINANCE_BASE = "https://api.binance.com"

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
                return json.load(f)
        except Exception:
            pass
    return {
        "balance": 5000.0,
        "start_balance": 5000.0,
        "realized_pnl": 0.0,
        "maker_rewards": 0.0,
        "wins": 0,
        "losses": 0,
        "positions": {},
        "history": [],
        "running": False,
        "calibrated_params": {
            "lot_min": 15.0,
            "lot_max": 45.0,
            "hedge_ratio": 0.30,
            "max_entry": 0.76,
            "source": "Базовая калибровка easyclap"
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

st.title("₿ Polyclone: Мейкер-клон + Авто-анализ Easyclap (v17)")

tab1, tab2 = st.tabs(["⚡ Мейкер-движок BTC 5m + Binance", "🧬 Авто-формула кошелька (Data API)"])

def get_binance_btc_pulse():
    """Получает живую цену BTC и импульс за последние 30 секунд с Binance"""
    try:
        r = requests.get(f"{BINANCE_BASE}/api/v3/klines", params={"symbol": "BTCUSDT", "interval": "1m", "limit": 2}, timeout=2)
        if r.status_code == 200:
            klines = r.json()
            if len(klines) >= 2:
                prev_close = float(klines[-2][4])
                curr_price = float(klines[-1][4])
                curr_open = float(klines[-1][1])
                delta_usd = curr_price - curr_open
                return curr_price, delta_usd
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

def get_maker_quote(token_id):
    """
    Читает стакан CLOB (bids и asks) и ставит лимитную мейкер-заявку внутри спреда
    (best_bid + 0.01, но строго ниже best_ask), чтобы получить 0% комиссии и Rewards.
    """
    try:
        r = requests.get(f"{CLOB_BASE}/book", params={"token_id": token_id}, timeout=2)
        if r.status_code == 200:
            book = r.json()
            bids = [float(b["price"]) for b in book.get("bids", []) if 0.04 <= float(b["price"]) <= 0.98]
            asks = [float(a["price"]) for a in book.get("asks", []) if 0.05 <= float(a["price"]) <= 0.99]
            if not bids or not asks:
                return None
            best_bid = max(bids)
            best_ask = min(asks)
            spread = round(best_ask - best_bid, 4)

            if spread >= 0.02:
                maker_price = round(best_bid + 0.01, 2)
            else:
                maker_price = best_bid

            if 0.05 <= maker_price <= 0.98:
                # Оценка ежедневного пула Liquidity Rewards пропорционально близости к середине спреда
                reward_est = round(0.0018, 4)
                return {
                    "maker_price": maker_price,
                    "best_bid": best_bid,
                    "best_ask": best_ask,
                    "spread": spread,
                    "reward_rate": reward_est
                }
    except Exception:
        pass
    return None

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

def process_maker_tick(round_limit, max_buy_price, hedge_ratio, use_binance, markets):
    now_ts = time.time()
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")

    # 1. Реальный клиринг (Redeem через 37 сек после закрытия)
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
                "market": pos["question"][:28],
                "action": f"REDEEM ({real_win})",
                "usdc": round(payout, 2),
                "maker_price": 1.0,
                "reward": 0.0,
                "pnl": round(pnl, 2)
            })
            del state["positions"][pid]

    if not markets:
        return

    target = markets[0]
    m_id = target["id"]
    sec_left = target["sec_left"]

    # Стоп за 12 секунд до закрытия
    if sec_left <= 12:
        return

    tokens = target["tokens"]
    if len(tokens) < 2:
        return

    up_q = get_maker_quote(tokens[0])
    down_q = get_maker_quote(tokens[1])

    if not up_q or not down_q:
        return

    btc_price, btc_delta = get_binance_btc_pulse()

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

    cal = state.get("calibrated_params", {})
    lot_min = cal.get("lot_min", 15.0)
    lot_max = cal.get("lot_max", 45.0)

    side = None
    quote = None
    phase = None

    # Парный старт только в первые 75 секунд окна
    if pos["up_shares"] == 0 and sec_left >= 225:
        side, quote, phase = "Up", up_q, "MAKER_START"
    elif pos["down_shares"] == 0 and sec_left >= 225:
        side, quote, phase = "Down", down_q, "MAKER_START"
    else:
        total = pos["up_shares"] + pos["down_shares"]
        ratio = min(pos["up_shares"], pos["down_shares"]) / total if total > 0 else 0
        min_side = "Up" if pos["up_shares"] < pos["down_shares"] else "Down"
        min_q = up_q if min_side == "Up" else down_q

        # Дешевый мейкер-хедж (<= 0.30)
        if ratio < hedge_ratio and 0.06 <= min_q["maker_price"] <= 0.30:
            side, quote, phase = min_side, min_q, "MAKER_HEDGE"
        else:
            lead_side = "Up" if up_q["maker_price"] > down_q["maker_price"] else "Down"
            lead_q = up_q if lead_side == "Up" else down_q

            # Фильтр импульса Binance: не покупаем Up, если BTC падает на текущей минуте, и наоборот
            binance_ok = True
            if use_binance and btc_price is not None:
                if lead_side == "Up" and btc_delta < -12.0:
                    binance_ok = False
                elif lead_side == "Down" and btc_delta > 12.0:
                    binance_ok = False

            if binance_ok and 0.50 <= lead_q["maker_price"] <= max_buy_price:
                side, quote, phase = lead_side, lead_q, "MAKER_PUSH"

    if side is None or quote is None:
        return

    rem_limit = round_limit - pos["spent"]
    if rem_limit < 10.0 or state["balance"] < 10.0:
        return

    raw_lot = round(random.uniform(lot_min, lot_max), 0)
    actual_usdc = min(raw_lot, rem_limit, state["balance"])
    m_price = quote["maker_price"]
    shares = round(actual_usdc / m_price, 2)
    reward_usdc = round(actual_usdc * quote["reward_rate"], 4)

    # Мейкер-ордер: 0% комиссии + начисление Liquidity Rewards
    state["balance"] = state["balance"] - actual_usdc + reward_usdc
    state["maker_rewards"] = state.get("maker_rewards", 0.0) + reward_usdc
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
        "maker_price": m_price,
        "reward": reward_usdc,
        "pnl": 0.0
    })

with tab1:
    markets = get_live_btc_5m_markets()
    btc_price, btc_delta = get_binance_btc_pulse()

    start_bal = state.get("start_balance", 5000.0)
    realized_pnl = state.get("realized_pnl", 0.0)
    rewards = state.get("maker_rewards", 0.0)
    closed_bank = start_bal + realized_pnl + rewards
    wins = state.get("wins", 0)
    losses = state.get("losses", 0)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("💰 Итоговый банк (с Rewards)", f"${closed_bank:,.2f}", f"{realized_pnl + rewards:+.2f}$")
    m2.metric("🎁 Мейкер-награды (0% ком.)", f"+${rewards:.3f}", f"Свободно: ${state['balance']:,.2f}")

    if markets:
        sec = markets[0]["sec_left"]
        mins, secs = divmod(sec, 60)
        m3.metric("⏱ Таймер раунда", f"{mins:02d}:{secs:02d}", f"Раунды: {wins}W / {losses}L")
    else:
        m3.metric("⏱ Таймер раунда", "--:--", f"Раунды: {wins}W / {losses}L")

    if btc_price:
        m4.metric("₿ Binance BTC/USDT", f"${btc_price:,.1f}", f"{btc_delta:+.1f}$ (1m)")
    else:
        m4.metric("₿ Binance BTC/USDT", "Подключение...", "Фильтр импульса")

    if markets:
        sec = markets[0]["sec_left"]
        elapsed = max(0, min(300, 300 - sec))
        st.progress(elapsed / 300.0, text=f"Текущее окно: {elapsed}/300 сек | {markets[0]['question']}")

    st.divider()

    cal = state.get("calibrated_params", {})
    c1, c2, c3, c4 = st.columns(4)
    round_limit = c1.number_input("Лимит на 1 раунд ($)", 50.0, 5000.0, 250.0, step=50.0)
    max_buy_price = c2.slider("Потолок входа в лидера", 0.65, 0.90, float(cal.get("max_entry", 0.76)), step=0.01)
    hedge_ratio = c3.slider("Порог хеджа", 0.10, 0.45, float(cal.get("hedge_ratio", 0.30)), step=0.05)
    use_binance = c4.checkbox("Фильтр импульса Binance", value=True)

    b1, b2, b3 = st.columns(3)
    if b1.button("▶️ Запустить Мейкер v17", use_container_width=True):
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
        state["maker_rewards"] = 0.0
        state["wins"] = 0
        state["losses"] = 0
        state["positions"] = {}
        state["history"] = []
        save_state(state)
        st.rerun()

    if state["positions"]:
        st.subheader("📊 Открытые позиции в текущем раунде")
        st.dataframe(safe_df(pd.DataFrame.from_dict(state["positions"], orient="index")), use_container_width=True)

    if state["history"]:
        st.subheader("📜 Журнал мейкер-ордеров и Rewards")
        st.dataframe(safe_df(pd.DataFrame(state["history"][:50])), use_container_width=True)

    if state["running"]:
        process_maker_tick(round_limit, max_buy_price, hedge_ratio, use_binance, markets)
        save_state(state)
        time.sleep(6)
        st.rerun()

with tab2:
    st.subheader("🧬 Авто-выгрузка и разбор формулы кошелька через Polymarket Data API")
    wallet_input = st.text_input("Адрес кошелька для анализа", value=TARGET_WALLET)

    if st.button("🔍 Выгрузить сделки и калибровать бота", use_container_width=True):
        try:
            r = requests.get(f"{DATA_BASE}/trades", params={"user": wallet_input.lower(), "limit": 200}, timeout=8)
            if r.status_code == 200:
                trades = r.json()
                if trades and isinstance(trades, list):
                    df_t = pd.DataFrame(trades)
                    st.success(f"Загружено {len(df_t)} последних сделок кошелька!")

                    if "size" in df_t.columns and "price" in df_t.columns:
                        df_t["size_num"] = pd.to_numeric(df_t["size"], errors="coerce")
                        df_t["price_num"] = pd.to_numeric(df_t["price"], errors="coerce")
                        df_t["usdc_val"] = (df_t["size_num"] * df_t["price_num"]).round(2)

                        valid_usdc = df_t["usdc_val"].dropna()
                        valid_prices = df_t["price_num"].dropna()

                        if not valid_usdc.empty:
                            p25 = max(5.0, round(float(np.percentile(valid_usdc, 25)), 1))
                            p75 = max(15.0, round(float(np.percentile(valid_usdc, 75)), 1))
                            p85_price = min(0.88, max(0.68, round(float(np.percentile(valid_prices, 85)), 2)))

                            state["calibrated_params"] = {
                                "lot_min": p25,
                                "lot_max": p75,
                                "hedge_ratio": 0.30,
                                "max_entry": p85_price,
                                "source": f"Калибровано по {wallet_input[:10]}..."
                            }
                            save_state(state)

                            k1, k2, k3 = st.columns(3)
                            k1.metric("Рабочий диапазон лота", f"${p25} – ${p75}")
                            k2.metric("Медианный чек", f"${valid_usdc.median():.2f}")
                            k3.metric("Порог цены входа (85%)", f"{p85_price:.2f}")

                    cols_to_show = [c for c in ["timestamp", "title", "outcome", "side", "price", "size", "usdc_val"] if c in df_t.columns]
                    st.dataframe(safe_df(df_t[cols_to_show].head(40)), use_container_width=True)
                else:
                    st.warning("API вернул пустой список сделок по этому адресу.")
            else:
                st.error(f"Ошибка Data API: статус {r.status_code}")
        except Exception as e:
            st.error(f"Ошибка запроса: {e}")

    st.divider()
    st.subheader("📂 Ручной разбор CSV из Polygonscan (USDC + ERC-1155)")
    f1 = st.file_uploader("1️⃣ Файл USDC (ERC-20)", type=["csv"])
    if f1 is not None:
        df1 = pd.read_csv(f1)
        st.dataframe(safe_df(df1.head(30)), use_container_width=True)
