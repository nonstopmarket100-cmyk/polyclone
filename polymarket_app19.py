"""
polymarket_app19.py
Стресс-тест симулятор (v19) для 5-минутных рынков BTC на Polymarket.

Особенности сборки v19:
- Моделирование Fill Rate и Adverse Selection (пропуск мейкер-заявок при уходе цены вверх,
  100% исполнение при движении цены против позиции).
- Консервативные рибейты (0.15%).
- Экстренный стоп-хедж (EMERGENCY_HEDGE) в последние 60-90 секунд при развороте Coinbase BTC/USD
  против перевеса по основной стороне (>= 70%).
- Счетчик реального Fill Rate % на главном экране.
- Сохранение состояния в bot_state_v19.json и выгрузка лога сделок в CSV.
"""

from __future__ import annotations

import json
import math
import random
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Dict, Optional

import streamlit as st
import pandas as pd

STATE_FILE = Path("bot_state_v19.json")


@dataclass
class TradeLog:
    round_num: int
    sec_left: int
    side: str
    action: str  # MAKER_FILL | SKIP | EMERGENCY_HEDGE | SETTLEMENT
    price: float
    size_usd: float
    btc_delta_pct: float
    note: str = ""


@dataclass
class SimConfig:
    bankroll: float = 1000.0
    round_budget: float = 100.0
    order_size: float = 10.0
    impulse_threshold_pct: float = 0.12
    rebate_rate: float = 0.0015  # 0.15% консервативный рибейт
    hedge_window_sec: int = 90
    hedge_imbalance_pct: float = 0.70
    seed: int = 42


class StressSimEngine:
    def __init__(self, cfg: SimConfig):
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.reset()

    def reset(self):
        self.cash = self.cfg.bankroll
        self.round_num = 0
        self.total_orders_placed = 0
        self.total_orders_filled = 0
        self.rebates_earned = 0.0
        self.realized_pnl = 0.0
        self.logs: List[TradeLog] = []

    def simulate_round(self) -> Dict[str, float]:
        self.round_num += 1
        budget_left = self.cfg.round_budget
        pos_up_usd = 0.0
        pos_down_usd = 0.0
        avg_up_price = 0.50
        avg_down_price = 0.50

        # Базовая вероятность направления раунда и внутрираундовый дрейф
        true_up_prob = self.rng.uniform(0.32, 0.68)
        btc_cum_pct = 0.0
        market_up_price = self.rng.uniform(0.42, 0.58)
        hedge_triggered = False

        # Шаги по 15 секунд внутри 300-секундного (5-минутного) раунда
        for elapsed in range(0, 300, 15):
            sec_left = 300 - elapsed
            prev_btc_pct = btc_cum_pct
            step_move = self.rng.gauss(0.03 if true_up_prob > 0.5 else -0.03, 0.09)
            btc_cum_pct += step_move
            btc_delta_step = btc_cum_pct - prev_btc_pct

            # Обновление условной цены UP на Polymarket
            target_up = min(0.95, max(0.05, 0.50 + btc_cum_pct * 1.4 + self.rng.gauss(0, 0.03)))
            price_diff = target_up - market_up_price
            market_up_price = round(min(0.95, max(0.05, market_up_price + price_diff * 0.6)), 2)
            market_down_price = round(max(0.05, 1.0 - market_up_price), 2)

            # Фильтр импульса Coinbase BTC/USD
            if abs(btc_cum_pct) >= self.cfg.impulse_threshold_pct and budget_left >= self.cfg.order_size:
                side = "UP" if btc_cum_pct >= 0 else "DOWN"
                limit_price = market_up_price if side == "UP" else market_down_price
                size = min(self.cfg.order_size, budget_left)

                self.total_orders_placed += 1

                # Моделирование неисполнения лимиток и Adverse Selection:
                # Если цена убежала в пользу стороны на >= 0.02 — заявка чаще пропускается (SKIP).
                # Если цена пошла против стороны (откат) — заявка исполняется на 100%.
                favorable_move = (side == "UP" and price_diff >= 0.02) or (
                    side == "DOWN" and price_diff <= -0.02
                )
                adverse_move = (side == "UP" and price_diff <= -0.015) or (
                    side == "DOWN" and price_diff >= 0.015
                )

                if adverse_move:
                    filled = True
                    reason = "Adverse selection (100% fill on pullback)"
                elif favorable_move:
                    filled = self.rng.random() < 0.25
                    reason = "Price ran away (high SKIP chance)"
                else:
                    filled = self.rng.random() < 0.65
                    reason = "Normal book fill"

                if filled:
                    self.total_orders_filled += 1
                    budget_left -= size
                    rebate = size * self.cfg.rebate_rate
                    self.rebates_earned += rebate

                    if side == "UP":
                        new_pos = pos_up_usd + size
                        avg_up_price = (
                            (pos_up_usd * avg_up_price + size * limit_price) / new_pos
                            if new_pos > 0
                            else limit_price
                        )
                        pos_up_usd = new_pos
                    else:
                        new_pos = pos_down_usd + size
                        avg_down_price = (
                            (pos_down_usd * avg_down_price + size * limit_price) / new_pos
                            if new_pos > 0
                            else limit_price
                        )
                        pos_down_usd = new_pos

                    self.logs.append(
                        TradeLog(
                            round_num=self.round_num,
                            sec_left=sec_left,
                            side=side,
                            action="MAKER_FILL",
                            price=limit_price,
                            size_usd=round(size, 2),
                            btc_delta_pct=round(btc_cum_pct, 3),
                            note=reason,
                        )
                    )
                else:
                    self.logs.append(
                        TradeLog(
                            round_num=self.round_num,
                            sec_left=sec_left,
                            side=side,
                            action="SKIP",
                            price=limit_price,
                            size_usd=round(size, 2),
                            btc_delta_pct=round(btc_cum_pct, 3),
                            note=reason,
                        )
                    )

            # Экстренный стоп-хедж (EMERGENCY_HEDGE) в последние 60-90 секунд
            total_pos = pos_up_usd + pos_down_usd
            if (
                not hedge_triggered
                and 60 <= sec_left <= self.cfg.hedge_window_sec
                and total_pos > 0
            ):
                up_share = pos_up_usd / total_pos
                down_share = pos_down_usd / total_pos

                # Разворот BTC против перевеса UP (>= 70%)
                if up_share >= self.cfg.hedge_imbalance_pct and btc_delta_step < -0.06:
                    hedge_size = round(pos_up_usd * 0.5, 2)
                    if hedge_size > 0:
                        pos_down_usd += hedge_size
                        avg_down_price = market_down_price
                        hedge_triggered = True
                        self.logs.append(
                            TradeLog(
                                round_num=self.round_num,
                                sec_left=sec_left,
                                side="DOWN",
                                action="EMERGENCY_HEDGE",
                                price=market_down_price,
                                size_usd=hedge_size,
                                btc_delta_pct=round(btc_cum_pct, 3),
                                note=f"UP share {up_share:.0%} + BTC reversal",
                            )
                        )
                # Разворот BTC против перевеса DOWN (>= 70%)
                elif down_share >= self.cfg.hedge_imbalance_pct and btc_delta_step > 0.06:
                    hedge_size = round(pos_down_usd * 0.5, 2)
                    if hedge_size > 0:
                        pos_up_usd += hedge_size
                        avg_up_price = market_up_price
                        hedge_triggered = True
                        self.logs.append(
                            TradeLog(
                                round_num=self.round_num,
                                sec_left=sec_left,
                                side="UP",
                                action="EMERGENCY_HEDGE",
                                price=market_up_price,
                                size_usd=hedge_size,
                                btc_delta_pct=round(btc_cum_pct, 3),
                                note=f"DOWN share {down_share:.0%} + BTC reversal",
                            )
                        )

        # Итог 5-минутного раунда (расчет по финальному движению BTC)
        outcome_up = btc_cum_pct >= 0
        up_shares = pos_up_usd / max(avg_up_price, 0.01)
        down_shares = pos_down_usd / max(avg_down_price, 0.01)

        payout = up_shares * 1.0 if outcome_up else down_shares * 1.0
        cost = pos_up_usd + pos_down_usd
        round_rebate = cost * self.cfg.rebate_rate
        round_pnl = (payout - cost) + round_rebate

        self.realized_pnl += round_pnl
        self.cash += round_pnl

        self.logs.append(
            TradeLog(
                round_num=self.round_num,
                sec_left=0,
                side="UP" if outcome_up else "DOWN",
                action="SETTLEMENT",
                price=1.0 if outcome_up else 0.0,
                size_usd=round(cost, 2),
                btc_delta_pct=round(btc_cum_pct, 3),
                note=f"Round PnL: ${round_pnl:+.2f} (rebate ${round_rebate:.2f})",
            )
        )

        return {
            "round": self.round_num,
            "pnl": round_pnl,
            "cost": cost,
            "bank": self.cash,
        }

    @property
    def fill_rate_pct(self) -> float:
        if self.total_orders_placed == 0:
            return 0.0
        return (self.total_orders_filled / self.total_orders_placed) * 100.0

    def save_state(self, path: Path = STATE_FILE):
        payload = {
            "cfg": asdict(self.cfg),
            "cash": self.cash,
            "round_num": self.round_num,
            "total_orders_placed": self.total_orders_placed,
            "total_orders_filled": self.total_orders_filled,
            "rebates_earned": self.rebates_earned,
            "realized_pnl": self.realized_pnl,
            "logs": [asdict(x) for x in self.logs],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    st.set_page_config(page_title="Polymarket v19 Stress Test", layout="wide")
    st.title("Polymarket 5m BTC Bot — Стресс-тест (v19)")

    with st.sidebar:
        st.header("Параметры стресс-теста")
        bankroll = st.number_input("Стартовый банк ($)", min_value=50.0, value=1000.0, step=50.0)
        round_budget = st.number_input("Бюджет на раунд ($)", min_value=10.0, value=100.0, step=10.0)
        order_size = st.number_input("Размер заявки ($)", min_value=1.0, value=10.0, step=1.0)
        impulse_pct = st.slider("Порог импульса BTC (%)", min_value=0.02, max_value=0.50, value=0.12, step=0.01)
        rebate_pct = st.number_input("Рибейт (%)", min_value=0.0, max_value=1.0, value=0.15, step=0.05)
        hedge_sec = st.slider("Окно Emergency Hedge (сек до конца)", min_value=15, max_value=150, value=90, step=5)
        imbalance_pct = st.slider("Порог перевеса для Hedge (%)", min_value=50, max_value=95, value=70, step=5)
        seed = st.number_input("Seed генератора", min_value=1, value=42, step=1)

    cfg = SimConfig(
        bankroll=bankroll,
        round_budget=round_budget,
        order_size=order_size,
        impulse_threshold_pct=impulse_pct,
        rebate_rate=rebate_pct / 100.0,
        hedge_window_sec=int(hedge_sec),
        hedge_imbalance_pct=imbalance_pct / 100.0,
        seed=int(seed),
    )

    if "engine" not in st.session_state or st.session_state.get("cfg_sig") != str(cfg):
        st.session_state.engine = StressSimEngine(cfg)
        st.session_state.cfg_sig = str(cfg)

    engine: StressSimEngine = st.session_state.engine

    col_a, col_b, col_c = st.columns([1, 1, 2])
    with col_a:
        if st.button("Прогнать 15 раундов", type="primary"):
            for _ in range(15):
                engine.simulate_round()
            engine.save_state()
    with col_b:
        if st.button("Сбросить симуляцию"):
            engine.reset()
            engine.save_state()

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Итоговый банк", f"${engine.cash:,.2f}", f"{engine.realized_pnl:+.2f}")
    c2.metric("Fill Rate %", f"{engine.fill_rate_pct:.1f}%", f"{engine.total_orders_filled}/{engine.total_orders_placed}")
    c3.metric("Сыграно раундов", f"{engine.round_num}")
    c4.metric("Рибейты (0.15%)", f"${engine.rebates_earned:,.2f}")

    if engine.logs:
        df = pd.DataFrame([asdict(x) for x in engine.logs])
        csv_data = df.to_csv(index=False).encode("utf-8")
        st.download_button(
            label="Скачать CSV-журнал сделок",
            data=csv_data,
            file_name="polymarket_v19_stress_log.csv",
            mime="text/csv",
        )
        st.dataframe(df, use_container_width=True, hide_index=True)
    else:
        st.info("Нажми «Прогнать 15 раундов», чтобы запустить стресс-тест v19.")


if __name__ == "__main__":
    main()
