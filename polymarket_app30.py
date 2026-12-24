import time
import json
import os
import random
from datetime import datetime, timezone
import requests
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Polymarket BTC 5m Bot v30", layout="wide")

STATE_FILE = "bot_state_v30.json"
GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"
COINBASE_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60"


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "running": False,
        "bank": 5000.0,
        "rounds": {},
        "logs": [],
        "last_tick_ts": None,
        "stats": {"submitted": 0, "filled": 0, "wins": 0, "losses": 0},
    }


def save_state(state):
    try:
        if len(state["logs"]) > 2500:
            state["logs"] = state["logs"][:2500]
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def get_btc_metrics():
    try:
        r = requests.get(COINBASE_CANDLES, timeout=4)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and len(data) >= 2:
                # [time, low, high, open, close, volume]
                c0 = data[0]
                c1 = data[1]
                price = float(c0[4])
                delta_1m = float(c0[4]) - float(c0[3])
                delta_2m = float(c0[4]) - float(c1[3])
                return {"ok": True, "price": price, "delta_1m": round(delta_1m, 2), "delta_2m": round(delta_2m, 2)}
    except Exception:
        pass
    return {"ok": False, "price": 0.0, "delta_1m": 0.0, "delta_2m": 0.0}


def get_current_5m_window():
    now_ts = int(time.time())
    start_ts = (now_ts // 300) * 300
    end_ts = start_ts + 300
    sec_elapsed = now_ts - start_ts
    sec_left = end_ts - now_ts
    slug = f"btc-updown-5m-{start_ts}"
    return start_ts, end_ts, sec_elapsed, sec_left, slug


def fetch_market_by_slug(slug):
    try:
        r = requests.get(f"{GAMMA_API}/events", params={"slug": slug}, timeout=5)
        if r.status_code == 200:
            events = r.json()
            if events and isinstance(events, list):
                markets = events[0].get("markets", [])
                if markets:
                    m = markets[0]
                    outcomes = json.loads(m.get("outcomes", "[]")) if isinstance(m.get("outcomes"), str) else m.get("outcomes", [])
                    clob_ids = json.loads(m.get("clobTokenIds", "[]")) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds", [])
                    prices = json.loads(m.get("outcomePrices", "[]")) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices", [])
                    closed = bool(m.get("closed", False))
                    up_idx = 0
                    down_idx = 1
                    for idx, name in enumerate(outcomes):
                        low = str(name).lower()
                        if "up" in low or "yes" in low:
                            up_idx = idx
                        elif "down" in low or "no" in low:
                            down_idx = idx
                    if len(clob_ids) >= 2:
                        return {
                            "ok": True,
                            "slug": slug,
                            "closed": closed,
                            "up_token": clob_ids[up_idx],
                            "down_token": clob_ids[down_idx],
                            "up_price_gamma": float(prices[up_idx]) if len(prices) > up_idx else 0.5,
                            "down_price_gamma": float(prices[down_idx]) if len(prices) > down_idx else 0.5,
                        }
    except Exception:
        pass
    return {"ok": False, "slug": slug}


def fetch_orderbook(token_id):
    try:
        r = requests.get(f"{CLOB_API}/book", params={"token_id": token_id}, timeout=4)
        if r.status_code == 200:
            book = r.json()
            bids = sorted(book.get("bids", []), key=lambda x: float(x["price"]), reverse=True)
            asks = sorted(book.get("asks", []), key=lambda x: float(x["price"]))
            best_bid = float(bids[0]["price"]) if bids else 0.01
            best_ask = float(asks[0]["price"]) if asks else 0.99
            ask_depth_usd = sum(float(a["price"]) * float(a["size"]) for a in asks[:3])
            bid_depth_usd = sum(float(b["price"]) * float(b["size"]) for b in bids[:3])
            return {
                "ok": True,
                "best_bid": round(best_bid, 4),
                "best_ask": round(best_ask, 4),
                "ask_depth_usd": round(ask_depth_usd, 2),
                "bid_depth_usd": round(bid_depth_usd, 2),
            }
    except Exception:
        pass
    return {"ok": False, "best_bid": 0.0, "best_ask": 1.0, "ask_depth_usd": 0.0, "bid_depth_usd": 0.0}


def log_event(state, slug, action, side, usdc, price, shares, pnl, btc_1m, depth_usd, sec_left, dt_gap, reason):
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    entry = {
        "time_utc": now_str,
        "slug": slug,
        "action": action,
        "side": side,
        "usdc": round(usdc, 2),
        "price": round(price, 4),
        "shares": round(shares, 2),
        "pnl": round(pnl, 2),
        "btc_1m": round(btc_1m, 2),
        "depth_usd": round(depth_usd, 2),
        "sec_left": int(sec_left),
        "dt_gap_sec": round(dt_gap, 1),
        "reason": reason,
    }
    state["logs"].insert(0, entry)


def settle_finished_rounds(state, btc_1m):
    now_ts = int(time.time())
    for slug, rdata in list(state["rounds"].items()):
        if rdata.get("settled"):
            continue
        end_ts = int(rdata.get("end_ts", 0))
        if now_ts < end_ts + 25:
            continue
        mkt = fetch_market_by_slug(slug)
        if not mkt.get("ok"):
            continue
        up_p = mkt.get("up_price_gamma", 0.5)
        dn_p = mkt.get("down_price_gamma", 0.5)
        winner = None
        if up_p >= 0.99:
            winner = "Up"
        elif dn_p >= 0.99:
            winner = "Down"
        if winner is None:
            continue

        up_sh = float(rdata.get("up_shares", 0.0))
        dn_sh = float(rdata.get("down_shares", 0.0))
        spent = float(rdata.get("spent", 0.0))
        payout = up_sh if winner == "Up" else dn_sh
        pnl = payout - spent

        state["bank"] = round(state["bank"] + payout, 2)
        rdata["settled"] = True
        rdata["winner"] = winner
        rdata["pnl"] = round(pnl, 2)
        if spent > 0:
            if pnl >= 0:
                state["stats"]["wins"] += 1
            else:
                state["stats"]["losses"] += 1

        log_event(
            state=state,
            slug=slug,
            action=f"REDEEM ({winner})",
            side=winner,
            usdc=payout,
            price=1.0,
            shares=payout,
            pnl=pnl,
            btc_1m=btc_1m,
            depth_usd=0.0,
            sec_left=0,
            dt_gap=0.0,
            reason=f"OFFICIAL_SETTLEMENT_{winner.upper()}",
        )


def run_tick(state, round_budget, max_entry_price, btc_brake, hedge_reserve_pct, max_share_imbalance, realistic_fill, log_every_tick):
    now_float = time.time()
    prev_ts = state.get("last_tick_ts")
    dt_gap = (now_float - prev_ts) if prev_ts else 0.0
    state["last_tick_ts"] = now_float

    btc = get_btc_metrics()
    btc_1m = btc["delta_1m"]
    settle_finished_rounds(state, btc_1m)

    start_ts, end_ts, sec_elapsed, sec_left, slug = get_current_5m_window()
    if dt_gap > 15.0:
        log_event(
            state=state,
            slug=slug,
            action="GAP_DETECTED",
            side="-",
            usdc=0.0,
            price=0.0,
            shares=0.0,
            pnl=0.0,
            btc_1m=btc_1m,
            depth_usd=0.0,
            sec_left=sec_left,
            dt_gap=dt_gap,
            reason=f"PROCESS_FROZEN_OR_OFFLINE_{int(dt_gap)}S",
        )

    if slug not in state["rounds"]:
        state["rounds"][slug] = {
            "start_ts": start_ts,
            "end_ts": end_ts,
            "up_shares": 0.0,
            "down_shares": 0.0,
            "up_spent": 0.0,
            "down_spent": 0.0,
            "spent": 0.0,
            "settled": False,
            "last_up_bid": None,
            "last_dn_bid": None,
        }

    rdata = state["rounds"][slug]
    up_sh = float(rdata["up_shares"])
    dn_sh = float(rdata["down_shares"])
    spent = float(rdata["spent"])

    # 1. Check Guaranteed Profit Lock
    min_payout = min(up_sh, dn_sh)
    if spent > 0 and min_payout > spent + 0.5:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", "-", 0.0, 0.0, 0.0, 0.0, btc_1m, 0.0, sec_left, dt_gap, "LOCKED_GUARANTEED_PROFIT")
        return

    # 2. Phase Budget & Hedge Reserve
    if sec_elapsed <= 90:
        phase_cap = round_budget * 0.35
        phase_name = "PHASE_1_35PCT"
    elif sec_elapsed <= 210:
        phase_cap = round_budget * 0.80
        phase_name = "PHASE_2_80PCT"
    else:
        phase_cap = round_budget * 1.00
        phase_name = "PHASE_3_100PCT"

    hedge_reserve = round_budget * (hedge_reserve_pct / 100.0)
    leader_budget_cap = max(20.0, round_budget - hedge_reserve)

    if spent >= phase_cap - 1.0:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", "-", 0.0, 0.0, 0.0, 0.0, btc_1m, 0.0, sec_left, dt_gap, f"LIMIT_{phase_name}")
        return

    mkt = fetch_market_by_slug(slug)
    if not mkt.get("ok"):
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", "-", 0.0, 0.0, 0.0, 0.0, btc_1m, 0.0, sec_left, dt_gap, "API_MARKET_NOT_READY")
        return

    up_book = fetch_orderbook(mkt["up_token"])
    dn_book = fetch_orderbook(mkt["down_token"])
    if not up_book["ok"] or not dn_book["ok"]:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", "-", 0.0, 0.0, 0.0, 0.0, btc_1m, 0.0, sec_left, dt_gap, "API_ORDERBOOK_ERROR")
        return

    up_maker = min(round(up_book["best_bid"] + 0.01, 3), max(0.01, round(up_book["best_ask"] - 0.005, 3)))
    dn_maker = min(round(dn_book["best_bid"] + 0.01, 3), max(0.01, round(dn_book["best_ask"] - 0.005, 3)))

    prev_up_bid = rdata.get("last_up_bid")
    prev_dn_bid = rdata.get("last_dn_bid")
    rdata["last_up_bid"] = up_book["best_bid"]
    rdata["last_dn_bid"] = dn_book["best_bid"]

    def execute_order(action_name, side_name, maker_px, book_info, prev_bid, max_lot_usd, reason_code):
        avail_depth = book_info["ask_depth_usd"] * 0.70
        if avail_depth < 5.0:
            if log_every_tick:
                log_event(state, slug, "TICK_SKIP", side_name, 0.0, maker_px, 0.0, 0.0, btc_1m, book_info["ask_depth_usd"], sec_left, dt_gap, "LOW_BOOK_DEPTH")
            return True

        lot = min(max_lot_usd, phase_cap - rdata["spent"], avail_depth, state["bank"])
        if lot < 5.0:
            if log_every_tick:
                log_event(state, slug, "TICK_SKIP", side_name, 0.0, maker_px, 0.0, 0.0, btc_1m, book_info["ask_depth_usd"], sec_left, dt_gap, "LOT_BELOW_5_USD")
            return True

        state["stats"]["submitted"] += 1
        # Realistic maker queue fill check
        if realistic_fill and prev_bid is not None and book_info["best_bid"] > prev_bid + 0.015:
            if random.random() < 0.45:
                log_event(state, slug, "ORDER_UNFILLED", side_name, lot, maker_px, 0.0, 0.0, btc_1m, book_info["ask_depth_usd"], sec_left, dt_gap, "PRICE_RAN_AWAY_QUEUE_MISS")
                return True

        shares_bought = lot / maker_px
        state["stats"]["filled"] += 1
        state["bank"] = round(state["bank"] - lot, 2)
        rdata["spent"] = round(rdata["spent"] + lot, 2)
        if side_name == "Up":
            rdata["up_shares"] = round(rdata["up_shares"] + shares_bought, 4)
            rdata["up_spent"] = round(rdata["up_spent"] + lot, 2)
        else:
            rdata["down_shares"] = round(rdata["down_shares"] + shares_bought, 4)
            rdata["down_spent"] = round(rdata["down_spent"] + lot, 2)

        log_event(state, slug, action_name, side_name, lot, maker_px, shares_bought, 0.0, btc_1m, book_info["ask_depth_usd"], sec_left, dt_gap, reason_code)
        return True

    # Rule A: Paired Start in first 75 seconds
    if sec_elapsed <= 75:
        if rdata["up_spent"] < 15.0 and 0.18 <= up_maker <= 0.65:
            execute_order("MAKER_START", "Up", up_maker, up_book, prev_up_bid, random.uniform(18, 28), "START_PAIR_UP")
            return
        if rdata["down_spent"] < 15.0 and 0.18 <= dn_maker <= 0.65:
            execute_order("MAKER_START", "Down", dn_maker, dn_book, prev_dn_bid, random.uniform(18, 28), "START_PAIR_DOWN")
            return

    # Rule B: Imbalance Protection / Cheap Hedge (uses reserved budget)
    share_diff = up_sh - dn_sh
    if share_diff > max_share_imbalance and dn_maker <= 0.34:
        execute_order("MAKER_HEDGE", "Down", dn_maker, dn_book, prev_dn_bid, random.uniform(16, 30), "REBALANCE_HEDGE_DOWN")
        return
    if -share_diff > max_share_imbalance and up_maker <= 0.34:
        execute_order("MAKER_HEDGE", "Up", up_maker, up_book, prev_up_bid, random.uniform(16, 30), "REBALANCE_HEDGE_UP")
        return

    # Rule C: Stop trading in final 25 seconds
    if sec_left <= 25:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", "-", 0.0, 0.0, 0.0, 0.0, btc_1m, 0.0, sec_left, dt_gap, "FINAL_25S_CUTOFF")
        return

    # Rule D: Leader Push (respecting hedge reserve cap)
    if up_maker >= dn_maker:
        leader_side, leader_px, leader_book, leader_prev, leader_spent = "Up", up_maker, up_book, prev_up_bid, rdata["up_spent"]
        btc_against = (btc["ok"] and btc_1m < -abs(btc_brake))
    else:
        leader_side, leader_px, leader_book, leader_prev, leader_spent = "Down", dn_maker, dn_book, prev_dn_bid, rdata["down_spent"]
        btc_against = (btc["ok"] and btc_1m > abs(btc_brake))

    if leader_spent >= leader_budget_cap:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", leader_side, 0.0, leader_px, 0.0, 0.0, btc_1m, leader_book["ask_depth_usd"], sec_left, dt_gap, "HEDGE_RESERVE_PROTECTED")
        return

    if leader_px > max_entry_price:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", leader_side, 0.0, leader_px, 0.0, 0.0, btc_1m, leader_book["ask_depth_usd"], sec_left, dt_gap, f"PRICE_ABOVE_MAX_{max_entry_price}")
        return

    if leader_px < 0.51:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", leader_side, 0.0, leader_px, 0.0, 0.0, btc_1m, leader_book["ask_depth_usd"], sec_left, dt_gap, "NO_CLEAR_LEADER_BELOW_051")
        return

    if btc_against:
        if log_every_tick:
            log_event(state, slug, "TICK_SKIP", leader_side, 0.0, leader_px, 0.0, 0.0, btc_1m, leader_book["ask_depth_usd"], sec_left, dt_gap, "BTC_CANDLE_BRAKE")
        return

    max_push_lot = min(random.uniform(22, 38), leader_budget_cap - leader_spent)
    execute_order("MAKER_PUSH", leader_side, leader_px, leader_book, leader_prev, max_push_lot, f"PUSH_{leader_side.upper()}_{phase_name}")


# ================= UI =================
state = load_state()

st.title("⚡ Polymarket BTC 5m Bot v30 — Полная телеметрия + Резерв хеджа")

c_btn1, c_btn2, c_btn3 = st.columns([1.2, 1.2, 2.6])
with c_btn1:
    if not state["running"]:
        if st.button("▶️ Запустить v30", use_container_width=True):
            state["running"] = True
            state["last_tick_ts"] = time.time()
            save_state(state)
            st.rerun()
    else:
        if st.button("⏸️ Пауза", use_container_width=True):
            state["running"] = False
            save_state(state)
            st.rerun()

with c_btn2:
    if st.button("🗑️ Сбросить тест ($5,000)", use_container_width=True):
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
        st.rerun()

with st.expander("⚙️ Настройки защиты, балансировки и телеметрии", expanded=False):
    col_s1, col_s2, col_s3 = st.columns(3)
    with col_s1:
        round_budget = st.number_input("Лимит раунда ($)", min_value=50.0, max_value=1000.0, value=250.0, step=25.0)
        max_entry_price = st.slider("Макс. цена входа", 0.65, 0.90, 0.80, 0.01)
    with col_s2:
        hedge_reserve_pct = st.slider("Резерв бюджета под хедж (%)", 10, 40, 25, 5)
        max_share_imbalance = st.number_input("Макс. перекос долей для хеджа", min_value=40, max_value=250, value=95, step=15)
    with col_s3:
        btc_brake = st.number_input("Тормоз против свечи BTC ($)", min_value=2.0, max_value=30.0, value=6.0, step=1.0)
        realistic_fill = st.checkbox("Учитывать недобор мейкер-очереди", value=True)
        log_every_tick = st.checkbox("Писать каждый 6-сек тик в журнал (Телеметрия)", value=True)

if state["running"]:
    run_tick(
        state=state,
        round_budget=round_budget,
        max_entry_price=max_entry_price,
        btc_brake=btc_brake,
        hedge_reserve_pct=hedge_reserve_pct,
        max_share_imbalance=max_share_imbalance,
        realistic_fill=realistic_fill,
        log_every_tick=log_every_tick,
    )
    save_state(state)

start_ts, end_ts, sec_elapsed, sec_left, active_slug = get_current_5m_window()
btc_now = get_btc_metrics()

m1, m2, m3, m4 = st.columns(4)
net_pnl = round(state["bank"] - 5000.0, 2)
m1.metric("Банк (чистый)", f"${state['bank']:,.2f}", f"{net_pnl:+.2f}$")
sub = state["stats"]["submitted"]
fil = state["stats"]["filled"]
fill_rate = round((fil / sub * 100.0), 1) if sub > 0 else 100.0
m2.metric("Счёт (W / L)", f"{state['stats']['wins']}W / {state['stats']['losses']}L", f"Fill Rate: {fill_rate}%")
m3.metric("До конца раунда", f"{sec_left} сек", active_slug.split("-")[-1])
m4.metric("Coinbase BTC/USD", f"${btc_now['price']:,.2f}" if btc_now["ok"] else "Ошибка API", f"1m: {btc_now['delta_1m']:+.2f}$")

st.subheader("📊 Активная позиция и защита баланса")
cur_r = state["rounds"].get(active_slug, {})
u_s = float(cur_r.get("up_shares", 0.0))
d_s = float(cur_r.get("down_shares", 0.0))
sp = float(cur_r.get("spent", 0.0))
lock_status = "✅ ПРИБЫЛЬ ЗАФИКСИРОВАНА" if (sp > 0 and min(u_s, d_s) > sp + 0.5) else "🛡️ В РАБОТЕ"
pos_df = pd.DataFrame([{
    "Раунд": active_slug,
    "Up доли": round(u_s, 2),
    "Down доли": round(d_s, 2),
    "Вложено ($)": round(sp, 2),
    "Выплата при Up ($)": round(u_s, 2),
    "Выплата при Down ($)": round(d_s, 2),
    "Статус": lock_status,
}])
st.dataframe(pos_df, use_container_width=True, hide_index=True)

st.subheader("📜 Полный журнал тиков, ордеров и выплат (с кодами причин)")
if state["logs"]:
    logs_df = pd.DataFrame(state["logs"])
    st.dataframe(logs_df, use_container_width=True, hide_index=True)
else:
    st.info("Журнал пуст. Нажмите «▶️ Запустить v30».")

if state["running"]:
    time.sleep(6)
    st.rerun()
