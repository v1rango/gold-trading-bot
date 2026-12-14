"""
BTC/USD 1H Liquidity Sweep engine (coded, Stage-2 BTC search winner).

Research (research/btc_search_a.md, Trendo-simulated on mt5_data 2024-07..2026-12):
  sweep entry (48h high/low swept & closed back inside, RSI extreme, ADX<=35,
  volume >= 1.1xVolSMA20), SL = 1.2*ATR1H, TP = 3R:
    FULL PF 1.41 (@$5 spread) / 1.39 (@$10) | IS 1.43 | OOS 1.38
    5.5 trades/month, ~$6.5/month at 0.01 lot (~$19.5 at 0.03, ~$32 at 0.05).
  The 30M/15M sweep variants lost their edge (PF <1); only the 1H version held.
Modeled on indices_bot's verified sweep concept (that repo is untouched);
indicators here are the `ta`-based ones used in the backtest above.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import pandas as pd

from config import BTC_DECIMALS
from strategies.multi_engine import _is_candle_fresh
from strategies.signals import Check, TradingSignal

logger = logging.getLogger(__name__)

BTC_SWEEP_STRATEGY_NAME = "سویپ نقدینگی BTC (1H)"
BTC_SWEEP_RR = 3.0


def _to_naive_utc_index(df: pd.DataFrame) -> pd.DataFrame:
    if getattr(df.index, "tz", None) is not None:
        out = df.copy()
        out.index = out.index.tz_convert("UTC").tz_localize(None)
        return out
    return df


def scan_btc_sweep_engine(
    df1h: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Tuple[List[TradingSignal], str]:
    """Evaluate 1H sweep-reversal on the last CLOSED bar (iloc[-2])."""
    if df1h is None or len(df1h) < 260:
        return [], "داده کافی برای BTC (1H) نیست"
    required = ("atr", "adx", "rsi")
    if not set(required).issubset(df1h.columns):
        return [], "اندیکاتورهای BTC آماده نیستند"
    df = _to_naive_utc_index(df1h)
    ts_bar = df.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=130, now_utc=now_utc):
        return [], "کندل 1H بیت‌کوین تازه نیست"
    t_eval = ts_bar + pd.Timedelta(hours=1)
    if t_eval.weekday() >= 5:
        return [], "تعطیلات پایان هفته"
    if not (7 <= t_eval.hour < 21):
        return [], "خارج از پنجره BTC (07-21 UTC)"

    r = df.iloc[-2]
    if any(pd.isna(r[c]) for c in required):
        return [], "اندیکاتورهای BTC هنوز آماده نیستند"
    atr, adx, rsi = float(r["atr"]), float(r["adx"]), float(r["rsi"])
    close, open_ = float(r["close"]), float(r["open"])
    if math.isnan(atr) or atr <= 0 or close <= 0:
        return [], "ATR نامعتبر BTC"
    if adx > 35:
        return [], f"ADX={adx:.1f} > 35 (روند پرشتاب، سویپ ممنوع)"
    if atr / close < 0.0015:
        return [], "نوسان نسبی کافی نیست"
    if "volume" in df.columns:
        vol_sma = float(df["volume"].iloc[-22:-2].mean()) if len(df) >= 22 else 0.0
        vol_val = float(r["volume"])
        if vol_sma > 0 and vol_val < 1.10 * vol_sma:
            return [], f"حجم جذب کافی نیست ({vol_val / vol_sma:.2f}x < 1.10x)"

    prev = df.iloc[-50:-2]
    prev_hi, prev_lo = float(prev["high"].max()), float(prev["low"].min())
    direction: Optional[str] = None
    detail = ""
    if float(r["high"]) > prev_hi and close < prev_hi and close < open_ and rsi > 55:
        direction = "SELL"
        detail = f"جاروب سقف ۴۸ساعته ({prev_hi:,.0f}) و برگشت نزولی | RSI={rsi:.1f}"
    elif float(r["low"]) < prev_lo and close > prev_lo and close > open_ and rsi < 45:
        direction = "BUY"
        detail = f"جاروب کف ۴۸ساعته ({prev_lo:,.0f}) و برگشت صعودی | RSI={rsi:.1f}"
    if direction is None:
        return [], f"منتظر جاروب نقدینگی 48H (High={prev_hi:,.0f} | Low={prev_lo:,.0f})"
    if abs(live_price - close) > 0.5 * atr:
        return [], "قیمت پس از کلوز کندل بیش از حد دور شده (Drift)"

    exec_entry = (
        float(ask_price)
        if (direction == "BUY" and ask_price is not None and ask_price > 0)
        else (
            float(bid_price)
            if (direction == "SELL" and bid_price is not None and bid_price > 0)
            else live_price
        )
    )
    sl_dist = max(10.0, 1.2 * atr)
    tp_dist = BTC_SWEEP_RR * sl_dist
    if direction == "BUY":
        sl = round(exec_entry - sl_dist, BTC_DECIMALS)
        tp = round(exec_entry + tp_dist, BTC_DECIMALS)
    else:
        sl = round(exec_entry + sl_dist, BTC_DECIMALS)
        tp = round(exec_entry - tp_dist, BTC_DECIMALS)
    checks = [
        Check("فیلتر رژیم ADX", True, f"ADX={adx:.1f} <= 35 ✅", 2.0),
        Check("جاروب نقدینگی 48H", True, detail + " ✅"),
        Check("مدیریت ریسک BTC", True, f"SL=${sl_dist:,.0f} (RR 1:3) ✅"),
    ]
    sig = TradingSignal(
        direction=direction,
        entry=round(exec_entry, BTC_DECIMALS),
        stop_loss=sl,
        take_profit=tp,
        rr_ratio=BTC_SWEEP_RR,
        win_probability=50.0,
        checks=checks,
        confluence=sum(1 for c in checks if c.passed),
        total_checks=len(checks),
        timeframe="1H Sweep",
        strategy_name=BTC_SWEEP_STRATEGY_NAME,
        candle_ts=str(ts_bar),
        symbol="BTC/USD",
        decimals=BTC_DECIMALS,
    )
    return [sig], "ستاپ سویپ نقدینگی BTC آماده شد"
