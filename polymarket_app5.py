import streamlit as st
import pandas as pd
import numpy as np
import requests
import json
import time
from datetime import datetime, timezone

st.set_page_config(page_title="Polymarket 5m Bot & Analyzer", layout="wide")

GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

# --- КОНСТАНТЫ СТРАТЕГИИ ---
BUY_INTERVAL = 5
STOP_BEFORE_END = 9
REDEEM_DELAY = 37
DEFAULT_BASE_SHARES = 6.0
HEDGE_RATIO = 0.35
LARGE_ORDER_PRICE_MIN = 0.94
TARGET_PROFIT_G = 1.20

def eff_price(p: float) -> float:
    return p + 0.05 * p * (1.0 - p)

def parse_list(val):
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return []
    return []

def fetch_active_5m_markets():
    now_ts = int(time.time())
    try:
        r = requests.get(
            f"{GAMMA_API}/events",
            params={"active": "true", "closed": "false", "limit": 100},
            timeout=8,
        )
        r.raise_for_status()
        events = r.json()
    except Exception as e:
        return [], str(e)

    found = []
    for ev in events:
        title = (ev.get("title") or "").lower()
        slug = (ev.get("slug") or "").lower()
        if ("up or down" not in title) and ("5m" not in slug) and ("5-min" not in title):
            continue
        for m in ev.get("markets") or []:
            if m.get("closed"):
                continue
            end_str = m.get("endDate") or ev.get("endDate")
            if not end_str:
                continue
            try:
                end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                end_ts = int(end_dt.timestamp())
            except Exception:
                continue
            sec_left = end_ts - now_ts
            if -60 <= sec_left <= 420:
                outcomes = parse_list(m.get("outcomes"))
                token_ids = parse_list(m.get("clobTokenIds"))
                if len(outcomes) >= 2 and len(token_ids) >= 2:
                    found.append({
                        "market_id": str(m.get("id")),
                        "question": m.get("question") or ev.get("title"),
                        "end_ts": end_ts,
                        "sec_left": sec_left,
                        "outcomes": outcomes[:2],
                        "token_ids": token_ids[:2],
                    })
    found.sort(key=lambda x: x["end_ts"])
    return found, None

def get_best_ask(token_id: str):
    try:
        r = requests.get(f"{CLOB_API}/book", params={"token_id": token_id}, timeout=5)
        r.raise_for_status()
        asks = r.json().get("asks") or []
        if not asks:
            return None
        prices = [float(a["price"]) for a in asks if float(a.get("size", 0)) > 0]
        return min(prices) if prices else None
    except Exception:
        return None

def check_market_resolution(market_id: str):
    try:
        r = requests.get(f"{GAMMA_API}/markets/{market_id}", timeout=6)
        r.raise_for_status()
        m = r.json()
        if not m.get("closed"):
            return None
        outcomes = parse_list(m.get("outcomes"))
        prices = [float(x) for x in parse_list(m.get("outcomePrices"))]
        for i, pr in enumerate(prices):
            if pr >= 0.95 and i < len(outcomes):
                return outcomes[i]
    except Exception:
        pass
    return None

# --- ИНИЦИАЛИЗАЦИЯ СОСТОЯНИЯ ---
if "sim" not in st.session_state:
    st.session_state.sim = {
        "running": False,
        "balance": 2000.0,
        "start_balance": 2000.0,
        "positions": {},  # market_id -> dict
        "trades": [],
        "last_tick": 0.0,
        "status_msg": "Остановлен",
    }

sim = st.session_state.sim

st.title("⚡ Polymarket 5m Живой Симулятор & Анализатор")

tab1, tab2 = st.tabs(["🤖 Живой 5m Симулятор (CLOB API)", "🔍 Анализатор логов Polygonscan (CSV)"])

# ==========================================
# ВКЛАДКА 1: ЖИВОЙ 5-МИНУТНЫЙ СИМУЛЯТОР
# ==========================================
with tab1:
    c1, c2, c3, c4 = st.columns([1.2, 1, 1, 1.3])
    new_bal = c1.number_input("Стартовый банк ($)", value=float(sim["start_balance"]), step=100.0)
    base_sh = c2.number_input("Базовый ордер (долей)", value=DEFAULT_BASE_SHARES, step=1.0)
    hedge_pct = c3.slider("Порог хеджа (%)", 10, 80, int(HEDGE_RATIO * 100), 5) / 100.0

    with c4:
        st.write("")
        b_col1, b_col2 = st.columns(2)
        if b_col1.button("▶️ Старт" if not sim["running"] else "⏸ Пауза", use_container_width=True):
            sim["running"] = not sim["running"]
            st.rerun()
        if b_col2.button("🔄 Сброс", use_container_width=True):
            st.session_state.sim = {
                "running": False,
                "balance": new_bal,
                "start_balance": new_bal,
                "positions": {},
                "trades": [],
                "last_tick": 0.0,
                "status_msg": "Сброшен",
            }
            st.rerun()

    # Шаг симуляции
    now_ts = int(time.time())
    if sim["running"] or st.button("⏭ Сделать 1 ручной тик рынка"):
        markets, err = fetch_active_5m_markets()
        if err:
            sim["status_msg"] = f"Ошибка API: {err}"
        elif not markets:
            sim["status_msg"] = "Ожидание ближайшего 5m рынка Up/Down..."
        else:
            m = markets[0]
            mid = m["market_id"]
            sec_left = m["sec_left"]
            out0, out1 = m["outcomes"][0], m["outcomes"][1]
            ask0 = get_best_ask(m["token_ids"][0])
            ask1 = get_best_ask(m["token_ids"][1])

            if mid not in sim["positions"]:
                sim["positions"][mid] = {
                    "question": m["question"],
                    "end_ts": m["end_ts"],
                    "outcomes": [out0, out1],
                    "shares": {out0: 0.0, out1: 0.0},
                    "cost": {out0: 0.0, out1: 0.0},
                    "redeemed": False,
                    "last_buy_ts": 0,
                }

            pos = sim["positions"][mid]
            sim["status_msg"] = f"Активен: {m['question']} | Осталось: {sec_left}с | {out0}: {ask0} / {out1}: {ask1}"

            # Проверка окна входа: от -60с до старта (360с до конца) до 9с до конца
            if ask0 is not None and ask1 is not None and (STOP_BEFORE_END < sec_left <= 360):
                if (now_ts - pos["last_buy_ts"]) >= BUY_INTERVAL:
                    # Определяем лидера (дороже) и страховку (дешевле)
                    if ask0 >= ask1:
                        l_out, l_p, h_out, h_p = out0, ask0, out1, ask1
                    else:
                        l_out, l_p, h_out, h_p = out1, ask1, out0, ask0

                    l_sh = pos["shares"][l_out]
                    h_sh = pos["shares"][h_out]

                    buy_side = None
                    buy_price = 0.0
                    buy_shares = 0.0
                    reason = ""

                    # 1. Добивание в конце раунда (FINISH_G)
                    if sec_left <= 300 and l_p >= LARGE_ORDER_PRICE_MIN:
                        ep = eff_price(l_p)
                        if ep < 0.995:
                            calc_sh = round(TARGET_PROFIT_G / (1.0 - ep), 2)
                            if sim["balance"] >= calc_sh * ep and l_sh < calc_sh * 1.5:
                                buy_side, buy_price, buy_shares = l_out, l_p, calc_sh
                                reason = "FINISH_G (добивание)"

                    # 2. Основное накопление и хеджирование (ACCUMULATE)
                    if buy_side is None:
                        phase = "PRE_START" if sec_left > 300 else "ACCUMULATE"
                        if l_sh == 0 or h_sh >= l_sh * hedge_pct:
                            if 0.20 <= l_p <= 0.88:
                                buy_side, buy_price, buy_shares = l_out, l_p, base_sh
                                reason = f"{phase}: Лидер"
                        else:
                            if 0.15 <= h_p <= 0.65:
                                buy_side, buy_price, buy_shares = h_out, h_p, base_sh
                                reason = f"{phase}: Хедж (<{int(hedge_pct*100)}%)"

                    if buy_side and buy_shares > 0:
                        ep = eff_price(buy_price)
                        usd_spent = round(buy_shares * ep, 4)
                        if sim["balance"] >= usd_spent:
                            sim["balance"] -= usd_spent
                            pos["shares"][buy_side] += buy_shares
                            pos["cost"][buy_side] += usd_spent
                            pos["last_buy_ts"] = now_ts
                            sim["trades"].append({
                                "Время (UTC)": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                                "Рынок": m["question"],
                                "Сек до конца": sec_left,
                                "Сторона": buy_side,
                                "Цена Ask": buy_price,
                                "Цена с комиссией": round(ep, 4),
                                "Долей": buy_shares,
                                "Сумма ($)": round(usd_spent, 2),
                                "Логика": reason,
                            })

        # Проверка автовыплат (REDEEM через 37 сек после конца)
        for mid, pos in sim["positions"].items():
            if not pos["redeemed"] and now_ts >= (pos["end_ts"] + REDEEM_DELAY):
                winner = check_market_resolution(mid)
                if winner and winner in pos["shares"]:
                    payout = pos["shares"][winner] * 1.0
                    sim["balance"] += payout
                    pos["redeemed"] = True
                    sim["trades"].append({
                        "Время (UTC)": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                        "Рынок": pos["question"],
                        "Сек до конца": 0,
                        "Сторона": f"REDEEM ({winner})",
                        "Цена Ask": 1.0,
                        "Цена с комиссией": 1.0,
                        "Долей": round(pos["shares"][winner], 2),
                        "Сумма ($)": round(payout, 2),
                        "Логика": "Автовыплата (+37с)",
                    })

    st.info(f"Статус: **{sim['status_msg']}**")

    # Метрики
    pnl = sim["balance"] - sim["start_balance"]
    m1, m2, m3 = st.columns(3)
    m1.metric("Текущий баланс", f"${sim['balance']:.2f}", f"{pnl:+.2f}$")
    m2.metric("Всего сделок", len(sim["trades"]))
    m3.metric("Активных/Закрытых раундов", len(sim["positions"]))

    # Текущие позиции по раундам
    if sim["positions"]:
        st.subheader("📦 Позиции по 5m раундам")
        pos_rows = []
        for mid, p in list(sim["positions"].items())[::-1]:
            o0, o1 = p["outcomes"][0], p["outcomes"][1]
            s0, s1 = p["shares"][o0], p["shares"][o1]
            c0, c1 = p["cost"][o0], p["cost"][o1]
            pos_rows.append({
                "Рынок": p["question"],
                f"Доли {o0}": round(s0, 2),
                f"Доли {o1}": round(s1, 2),
                "Вложено ($)": round(c0 + c1, 2),
                "Статус": "✅ Выплачено" if p["redeemed"] else "⏳ В игре",
            })
        st.dataframe(pd.DataFrame(pos_rows), use_container_width=True)

    if sim["trades"]:
        st.subheader("📜 Лента ордеров симулятора")
        df_tr = pd.DataFrame(sim["trades"]).iloc[::-1]
        st.dataframe(df_tr, use_container_width=True)
        csv_data = df_tr.to_csv(index=False).encode("utf-8")
        st.download_button("⬇️ Скачать sim_trades.csv", csv_data, "sim_trades.csv", "text/csv")

    if sim["running"]:
        time.sleep(5)
        st.rerun()

# ==========================================
# ВКЛАДКА 2: УМНЫЙ АНАЛИЗАТОР CSV
# ==========================================
with tab2:
    st.subheader("Диагностика и разбор файлов Polygonscan (USDC + ERC-1155)")
    st.write("Загрузите один или два CSV-файла — программа покажет их временной диапазон и разберет логику сделок даже без пересечения.")

    col_u1, col_u2 = st.columns(2)
    f_usdc = col_u1.file_uploader("1️⃣ Файл USDC (ERC-20)", type=["csv"], key="u_csv")
    f_nft = col_u2.file_uploader("2️⃣ Файл долей Yes/No (ERC-1155)", type=["csv"], key="n_csv")

    def inspect_df(df, label):
        st.markdown(f"#### 📄 Анализ: {label} ({len(df)} строк)")
        ts_col = next((c for c in df.columns if "unix" in c.lower() or "timestamp" in c.lower()), None)
        dt_col = next((c for c in df.columns if "datetime" in c.lower() or "date" in c.lower()), None)
        if dt_col:
            st.write(f"Период дат: от **{df[dt_col].iloc[-1]}** до **{df[dt_col].iloc[0]}**")
        elif ts_col:
            d_min = pd.to_datetime(df[ts_col].min(), unit="s", errors="coerce")
            d_max = pd.to_datetime(df[ts_col].max(), unit="s", errors="coerce")
            st.write(f"Период (UTC): от **{d_min}** до **{d_max}**")

        if ts_col:
            s_ts = pd.to_numeric(df[ts_col], errors="coerce").dropna().sort_values()
            diffs = s_ts.diff().dropna()
            diffs_in_round = diffs[(diffs > 0) & (diffs <= 60)]
            if not diffs_in_round.empty:
                st.write(f"⏱ Интервал между сделками внутри раунда: медиана **{diffs_in_round.median():.1f} сек**, среднее **{diffs_in_round.mean():.1f} сек**")

        val_col = next((c for c in df.columns if "value" in c.lower() or "quantity" in c.lower()), None)
        if val_col:
            vals = df[val_col].astype(str).str.replace(",", "").str.replace("$", "")
            num_vals = pd.to_numeric(vals, errors="coerce").dropna()
            if not num_vals.empty:
                top_sizes = num_vals.round(2).value_counts().head(7).reset_index()
                top_sizes.columns = ["Размер ордера", "Кол-во раз"]
                st.dataframe(top_sizes, use_container_width=True)

        st.dataframe(df.head(5), use_container_width=True)

    df1 = pd.read_csv(f_usdc) if f_usdc else None
    df2 = pd.read_csv(f_nft) if f_nft else None

    if df1 is not None:
        inspect_df(df1, "Файл 1 (USDC)")
    if df2 is not None:
        inspect_df(df2, "Файл 2 (Доли Yes/No)")

    if df1 is not None and df2 is not None:
        h1 = next((c for c in df1.columns if "hash" in c.lower()), None)
        h2 = next((c for c in df2.columns if "hash" in c.lower()), None)
        if h1 and h2:
            df1["__h"] = df1[h1].astype(str).str.lower().str.strip()
            df2["__h"] = df2[h2].astype(str).str.lower().str.strip()
            merged = pd.merge(df1, df2, on="__h", suffixes=("_usdc", "_nft"))
            st.success(f"Совпавших транзакций по хэшу: **{len(merged)}**")
            if not merged.empty:
                st.dataframe(merged.head(20), use_container_width=True)
