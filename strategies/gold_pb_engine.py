"""
XAU/USD Phase-2 Verified Pullback Limit Engine — PB_LIMIT_EUR25.

Research-verified in isolated Gold sandbox (250k M5 bars, 2023-05..2026-12, zero lookahead,
SL-first, MT5 spread column + $7/lot round-turn commission + slippage + Tehran 23:55 flat):
  IS  : 155 trades (6.1/mo) | WR 44.5% | EffRR 1.79 | PF 1.44 | Exp +0.253R | MaxDD 8.2R
  OOS :  94 trades (5.5/mo) | WR 40.4% | EffRR 1.85 | PF 1.26 | Exp +0.151R | MaxDD 8.1R
  FULL: 249 trades (5.9/mo) | WR 43.0% | EffRR 1.82 | PF 1.37 | Net +53.5R  | 4/4 years positive
  1.5x spread stress: PF 1.42 (IS) / 1.26 (OOS), Net +51.5R.

Rules (100% causal, closed-bar only):
  - Gold H1 bias (closed iloc[-2]): close vs EMA50/EMA200 alignment + ADX >= 25.0
  - Cross-asset EUR/USD H1 confirm (closed iloc[-2]): BUY gold requires EUR close > EMA50
    (weak USD); SELL gold requires EUR close < EMA50 (strong USD)
  - M15 EMA20 pullback + close >/< EMA20 & VWAP inside UTC windows (07-09, 11-17)
  - LIMIT order at EMA20(15M), 30-min TTL, SL = 3-bar swing +/- 0.15*ATR15, TP = 2.0*risk
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import List, Optional, Tuple

import pandas as pd

from config import (
    GOLD_PB_DECIMALS,
    GOLD_PB_MAX_WAIT_MIN,
    GOLD_PB_MIN_ADX,
    GOLD_PB_RR_RATIO,
    GOLD_PB_STRATEGY_NAME,
)
from strategies.eurusd_engine import _to_naive_utc_index, can_send_eurusd_signal, record_eurusd_signal
from strategies.multi_engine import _is_candle_fresh
from strategies.signals import Check, TradingSignal

logger = logging.getLogger(__name__)

GOLD_PB_WINDOWS_UTC: Tuple[Tuple[float, float], ...] = ((7.0, 9.0), (11.0, 17.0))
GOLD_PB_TOUCH_ATR = 0.15
GOLD_PB_SL_BUF_ATR = 0.15
GOLD_PB_MIN_RISK_ATR = 0.5
GOLD_PB_MAX_RISK_ATR = 1.6


def can_send_gold_pb_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
    cooldown_minutes: int = 45,
) -> Tuple[bool, str]:
    """Check bar dedup and direction cooldown for Gold PB Limit."""
    return can_send_eurusd_signal(sig, state, now_utc=now_utc, cooldown_minutes=cooldown_minutes)


def record_gold_pb_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
) -> None:
    record_eurusd_signal(sig, state, now_utc=now_utc)


def get_gold_pb_htf_bias(
    df1h: Optional[pd.DataFrame],
    eur_df1h: Optional[pd.DataFrame] = None,
    min_adx: float = GOLD_PB_MIN_ADX,
) -> Tuple[Optional[str], str]:
    """Inspect Gold H1 bias + EUR/USD H1 cross-confirmation on last CLOSED bars."""
    if df1h is None or len(df1h) < 205:
        return None, "داده کافی برای تایم‌فریم 1H طلا نیست"
    required = ("close", "ema_50", "ema_200", "adx")
    if not set(required).issubset(df1h.columns):
        return None, "اندیکاتورهای 1H طلا آماده نیستند"

    r = df1h.iloc[-2]
    if any(pd.isna(r[c]) for c in required):
        return None, "اندیکاتورهای 1H طلا هنوز آماده نیستند"

    c, e50, e200, adx = float(r["close"]), float(r["ema_50"]), float(r["ema_200"]), float(r["adx"])
    gold_dir: Optional[str] = None
    if c > e50 and e50 > e200 and adx >= min_adx:
        gold_dir = "BUY"
    elif c < e50 and e50 < e200 and adx >= min_adx:
        gold_dir = "SELL"
    else:
        if adx < min_adx:
            return None, f"روند 1H خنثی / ضعیف (ADX {adx:.1f} < {min_adx:.0f}) ⚪"
        return None, "ساختار EMA50/200 طلا هم‌راستا نیست ⚪"

    if eur_df1h is not None and len(eur_df1h) >= 55 and {"close", "ema_50"}.issubset(eur_df1h.columns):
        er = eur_df1h.iloc[-2]
        if not pd.isna(er["close"]) and not pd.isna(er["ema_50"]):
            eur_bull = float(er["close"]) > float(er["ema_50"])
            if gold_dir == "BUY" and not eur_bull:
                return None, "طلا صعودی است اما EUR/USD H1 تایید ضعف دلار نمی‌دهد ⚪"
            if gold_dir == "SELL" and eur_bull:
                return None, "طلا نزولی است اما EUR/USD H1 تایید قدرت دلار نمی‌دهد ⚪"
            arrow = "🟢" if gold_dir == "BUY" else "🔴"
            label = "صعودی" if gold_dir == "BUY" else "نزولی"
            return gold_dir, f"روند 1H طلا: {label} (ADX {adx:.1f}) + تایید EUR/USD {arrow}"

    return None, "داده تایید EUR/USD (1H) موجود نیست"


def _in_gold_windows(ts_open: pd.Timestamp) -> bool:
    h = ts_open.hour + ts_open.minute / 60.0
    return any(a <= h < b for a, b in GOLD_PB_WINDOWS_UTC)


def scan_gold_pb_engine(
    df15m: pd.DataFrame,
    df1h: pd.DataFrame,
    eur_df1h: Optional[pd.DataFrame],
    live_price: float,
    now_utc: Optional[datetime] = None,
) -> Tuple[List[TradingSignal], str, str]:
    """Evaluate PB_LIMIT_EUR25 on the last CLOSED M15 candle (iloc[-2])."""
    htf_dir, htf_text = get_gold_pb_htf_bias(df1h, eur_df1h=eur_df1h)

    if df15m is None or len(df15m) < 35 or df1h is None or len(df1h) < 205:
        return [], htf_text, "داده کافی برای تحلیل پولبک طلا نیست"
    if eur_df1h is None or len(eur_df1h) < 55:
        return [], htf_text, "داده کافی برای تایید EUR/USD (1H) نیست"

    req15 = ("open", "high", "low", "close", "ema_20", "vwap", "atr")
    if not set(req15).issubset(df15m.columns):
        return [], htf_text, "اندیکاتورهای 15M طلا آماده نیستند"

    df = _to_naive_utc_index(df15m)
    d1h = _to_naive_utc_index(df1h)
    deur = _to_naive_utc_index(eur_df1h)

    ts_15 = df.index[-2]
    ts_1h = d1h.index[-2]
    ts_eur = deur.index[-2]

    if not _is_candle_fresh(ts_15, max_age_minutes=25, now_utc=now_utc):
        return [], htf_text, "کندل 15M طلا تازه نیست"
    if not _is_candle_fresh(ts_1h, max_age_minutes=130, now_utc=now_utc):
        return [], htf_text, "کندل 1H طلا تازه نیست"
    if not _is_candle_fresh(ts_eur, max_age_minutes=130, now_utc=now_utc):
        return [], htf_text, "کندل 1H یورو برای تایید طلا تازه نیست"

    if ts_15.weekday() >= 5:
        return [], htf_text, "تعطیلات پایان هفته"
    if not _in_gold_windows(ts_15):
        return [], htf_text, "خارج از پنجره طلایی (07-09 و 11-17 UTC)"
    if htf_dir is None:
        return [], htf_text, htf_text

    r = df.iloc[-2]
    if any(pd.isna(r[c]) for c in req15):
        return [], htf_text, "مقادیر اندیکاتور 15M طلا کامل نیست"

    atr = float(r["atr"])
    ema20 = float(r["ema_20"])
    vwap = float(r["vwap"])
    close = float(r["close"])
    low = float(r["low"])
    high = float(r["high"])
    if not math.isfinite(atr) or atr <= 0 or not math.isfinite(ema20) or not math.isfinite(vwap):
        return [], htf_text, "ATR/EMA20 نامعتبر است"

    swing3_low = float(df["low"].iloc[-4:-1].min())
    swing3_high = float(df["high"].iloc[-4:-1].max())
    adx_1h = float(d1h.iloc[-2]["adx"])

    direction: Optional[str] = None
    limit_px = ema20
    sl = 0.0
    tp = 0.0
    risk = 0.0

    if htf_dir == "BUY":
        touched = low <= ema20 + GOLD_PB_TOUCH_ATR * atr
        confirm = close > ema20 and close > vwap
        if not (touched and confirm):
            return [], htf_text, "منتظر پولبک صعودی 15M به EMA20 و کلوز بالای VWAP"
        sl = swing3_low - GOLD_PB_SL_BUF_ATR * atr
        risk = limit_px - sl
        if not (GOLD_PB_MIN_RISK_ATR * atr <= risk <= GOLD_PB_MAX_RISK_ATR * atr):
            return [], htf_text, f"فاصله استاپ خارج از باند مجاز ATR است (risk=${risk:.2f})"
        tp = limit_px + GOLD_PB_RR_RATIO * risk
        if live_price >= tp or live_price <= sl:
            return [], htf_text, "قیمت لحظه‌ای از محدوده لیمیت خارج شده است"
        direction = "BUY"
    else:
        touched = high >= ema20 - GOLD_PB_TOUCH_ATR * atr
        confirm = close < ema20 and close < vwap
        if not (touched and confirm):
            return [], htf_text, "منتظر پولبک نزولی 15M به EMA20 و کلوز زیر VWAP"
        sl = swing3_high + GOLD_PB_SL_BUF_ATR * atr
        risk = sl - limit_px
        if not (GOLD_PB_MIN_RISK_ATR * atr <= risk <= GOLD_PB_MAX_RISK_ATR * atr):
            return [], htf_text, f"فاصله استاپ خارج از باند مجاز ATR است (risk=${risk:.2f})"
        tp = limit_px - GOLD_PB_RR_RATIO * risk
        if live_price <= tp or live_price >= sl:
            return [], htf_text, "قیمت لحظه‌ای از محدوده لیمیت خارج شده است"
        direction = "SELL"

    checks = [
        Check("روند 1H طلا", True, f"ADX={adx_1h:.1f} >= {GOLD_PB_MIN_ADX:.0f} + EMA50/200 ✅", 2.0),
        Check("تایید یورو (USD)", True, "EUR/USD H1 هم‌جهت با تضعیف/تقویت دلار ✅"),
        Check("پولبک EMA20 (15M)", True, f"لیمیت روی ${limit_px:,.2f} + تایید VWAP ✅"),
        Check("مدیریت ریسک طلا", True, f"SL ${risk:.2f} | RR 1:{GOLD_PB_RR_RATIO:.1f} | اعتبار {GOLD_PB_MAX_WAIT_MIN}m ✅"),
    ]
    sig = TradingSignal(
        direction=direction,
        entry=round(limit_px, GOLD_PB_DECIMALS),
        stop_loss=round(sl, GOLD_PB_DECIMALS),
        take_profit=round(tp, GOLD_PB_DECIMALS),
        rr_ratio=GOLD_PB_RR_RATIO,
        win_probability=43.0,
        checks=checks,
        confluence=len(checks),
        total_checks=len(checks),
        timeframe="15M Limit",
        strategy_name=GOLD_PB_STRATEGY_NAME,
        candle_ts=str(ts_15),
        symbol="XAU/USD",
        decimals=GOLD_PB_DECIMALS,
        order_type="LIMIT",
        valid_minutes=GOLD_PB_MAX_WAIT_MIN,
    )
    return [sig], htf_text, "ستاپ پولبک لیمیت طلا (EUR-Confirm) آماده شد"
