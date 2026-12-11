"""
GBP/USD 1H Volatility Squeeze Breakout Engine — "استراتژی زن خیانتکار".
Backtest-verified (PEPPERSTONE:GBPUSD 1H, 11 months / 5,784 bars, SL cap 25p):
  76 trades (~7.5/mo) | WR 48.7% | PF 1.43 | Net +17.51R | IS PF 1.41 | OOS PF 1.50
Isolated completely from the EUR/USD engines and state.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import List, Optional, Tuple

import pandas as pd

from config import (
    GBPUSD_DECIMALS,
    GBPUSD_DEDUP_MINUTES,
    GBPUSD_MAX_SL_PIPS,
    GBPUSD_MIN_SL_PIPS,
    GBPUSD_PIP,
    GBPUSD_RR_RATIO,
    GBPUSD_STRATEGY_NAME,
    GBPUSD_UTC_END_HOUR,
    GBPUSD_UTC_START_HOUR,
)
from strategies.eurusd_engine import _to_naive_utc_index, can_send_eurusd_signal, record_eurusd_signal
from strategies.multi_engine import _is_candle_fresh
from strategies.signals import Check, TradingSignal

logger = logging.getLogger(__name__)


def can_send_gbpusd_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
    cooldown_minutes: int = GBPUSD_DEDUP_MINUTES,
) -> Tuple[bool, str]:
    """Check bar dedup and 1H direction cooldown for GBP/USD."""
    return can_send_eurusd_signal(sig, state, now_utc=now_utc, cooldown_minutes=cooldown_minutes)


def record_gbpusd_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
) -> None:
    record_eurusd_signal(sig, state, now_utc=now_utc)


def get_gbpusd_trend_label(df1h: pd.DataFrame) -> Tuple[Optional[str], str]:
    """Inspect EMA50/EMA200 alignment on closed 1H bar."""
    if len(df1h) < 205:
        return None, "داده کافی برای پوند (1H) نیست"
    c = df1h["close"]
    ema50 = c.ewm(span=50, adjust=False).mean().iloc[-2]
    ema200 = c.ewm(span=200, adjust=False).mean().iloc[-2]
    if pd.isna(ema50) or pd.isna(ema200):
        return None, "EMA پوند هنوز آماده نیست"
    if ema50 > ema200:
        return "BUY", "روند 1H پوند: صعودی (EMA50 > EMA200) 🟢"
    if ema50 < ema200:
        return "SELL", "روند 1H پوند: نزولی (EMA50 < EMA200) 🔴"
    return None, "روند 1H پوند: خنثی ⚪"


def scan_gbpusd_squeeze_engine(
    df1h: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Tuple[List[TradingSignal], str, str]:
    """
    Evaluate GBP/USD 1H BB/KC Squeeze Breakout ("استراتژی زن خیانتکار") on closed bar iloc[-2].
    """
    _, trend_text = get_gbpusd_trend_label(df1h)
    if len(df1h) < 205:
        return [], trend_text, "داده کافی برای 1H پوند وجود ندارد"

    df = _to_naive_utc_index(df1h).copy()
    ts_bar = df.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=85, now_utc=now_utc):
        return [], trend_text, "کندل 1H پوند تازه نیست"

    t_eval = ts_bar + pd.Timedelta(hours=1)
    if t_eval.weekday() >= 5:
        return [], trend_text, "تعطیلات پایان هفته"
    if not (GBPUSD_UTC_START_HOUR <= t_eval.hour < GBPUSD_UTC_END_HOUR):
        return [], trend_text, f"خارج از پنجره فعال پوند ({GBPUSD_UTC_START_HOUR:02d}:00-{GBPUSD_UTC_END_HOUR:02d} UTC)"

    c, h, l = df["close"], df["high"], df["low"]
    df["ema_50"] = c.ewm(span=50, adjust=False).mean()
    df["ema_200"] = c.ewm(span=200, adjust=False).mean()
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    df["atr14"] = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()

    sma20 = c.rolling(20).mean()
    std20 = c.rolling(20).std()
    df["bb_u"] = sma20 + 2.0 * std20
    df["bb_l"] = sma20 - 2.0 * std20
    df["bb_w"] = (df["bb_u"] - df["bb_l"]) / sma20
    df["bb_w_q25"] = df["bb_w"].rolling(100).quantile(0.25)

    ema20 = c.ewm(span=20, adjust=False).mean()
    kc_u = ema20 + 1.5 * df["atr14"]
    kc_l = ema20 - 1.5 * df["atr14"]
    df["squeeze"] = (df["bb_u"] < kc_u) & (df["bb_l"] > kc_l)

    r = df.iloc[-2]
    p = df.iloc[-3]
    req = [r["atr14"], r["ema_50"], r["ema_200"], r["bb_u"], r["bb_l"], r["bb_w_q25"], p["bb_w"], p["bb_w_q25"]]
    if any(pd.isna(v) for v in req):
        return [], trend_text, "اندیکاتورهای 1H پوند هنوز آماده نیستند"

    # Require squeeze compression in the 3 bars immediately prior to breakout bar
    was_squeeze = bool(df.iloc[-5:-2]["squeeze"].any() or (float(p["bb_w"]) <= float(p["bb_w_q25"])))
    if not was_squeeze:
        return [], trend_text, "منتظر فشردگی نوسان (Squeeze) در 1H پوند"

    atr = float(r["atr14"])
    if math.isnan(atr) or atr <= 0:
        return [], trend_text, "ATR نامعتبر"

    direction: Optional[str] = None
    if float(r["ema_50"]) > float(r["ema_200"]) and float(r["close"]) > float(r["bb_u"]) and float(r["close"]) > float(r["open"]):
        direction = "BUY"
    elif float(r["ema_50"]) < float(r["ema_200"]) and float(r["close"]) < float(r["bb_l"]) and float(r["close"]) < float(r["open"]):
        direction = "SELL"

    if direction is None:
        return [], trend_text, "فشردگی برقرار است — منتظر شکست تمیز باند بولینگر"

    if abs(live_price - float(r["close"])) > 0.5 * atr:
        return [], trend_text, "قیمت پس از کلوز کندل بیش از حد دور شده (Drift)"

    exec_entry = (
        float(ask_price)
        if (direction == "BUY" and ask_price is not None and ask_price > 0)
        else (
            float(bid_price)
            if (direction == "SELL" and bid_price is not None and bid_price > 0)
            else live_price
        )
    )

    sl_pips = min(max(1.5 * atr / GBPUSD_PIP, GBPUSD_MIN_SL_PIPS), GBPUSD_MAX_SL_PIPS)
    sl_dist = sl_pips * GBPUSD_PIP
    tp_dist = GBPUSD_RR_RATIO * sl_dist

    if direction == "BUY":
        sl = round(exec_entry - sl_dist, GBPUSD_DECIMALS)
        tp = round(exec_entry + tp_dist, GBPUSD_DECIMALS)
        checks = [
            Check("روند کلان 1H", True, "EMA50 > EMA200 صعودی ✅", 2.0),
            Check("فشردگی نوسان", True, "فشردگی BB/Keltner پیش از شکست ✅"),
            Check("شکست صعودی باند", True, f"کلوز بالای {r['bb_u']:.5f} با کندل صعودی ✅"),
            Check("مدیریت ریسک پوند", True, f"SL کنترل‌شده: {sl_pips:.1f} pips (سقف {GBPUSD_MAX_SL_PIPS:.0f}p) ✅"),
        ]
    else:
        sl = round(exec_entry + sl_dist, GBPUSD_DECIMALS)
        tp = round(exec_entry - tp_dist, GBPUSD_DECIMALS)
        checks = [
            Check("روند کلان 1H", True, "EMA50 < EMA200 نزولی ✅", 2.0),
            Check("فشردگی نوسان", True, "فشردگی BB/Keltner پیش از شکست ✅"),
            Check("شکست نزولی باند", True, f"کلوز زیر {r['bb_l']:.5f} با کندل نزولی ✅"),
            Check("مدیریت ریسک پوند", True, f"SL کنترل‌شده: {sl_pips:.1f} pips (سقف {GBPUSD_MAX_SL_PIPS:.0f}p) ✅"),
        ]

    sig = TradingSignal(
        direction=direction,
        entry=round(exec_entry, GBPUSD_DECIMALS),
        stop_loss=sl,
        take_profit=tp,
        rr_ratio=GBPUSD_RR_RATIO,
        win_probability=49.0,
        checks=checks,
        confluence=sum(1 for c in checks if c.passed),
        total_checks=len(checks),
        timeframe="1H Squeeze",
        strategy_name=GBPUSD_STRATEGY_NAME,
        candle_ts=str(ts_bar),
        symbol="GBP/USD",
        decimals=GBPUSD_DECIMALS,
    )
    return [sig], trend_text, "ستاپ انفجار نوسان (زن خیانتکار) روی پوند آماده شد"


def _gbp_htf_trend_strict(df1h: pd.DataFrame) -> Optional[str]:
    """GBP H1 trend for the Stage-2 pullback: EMA50 vs EMA200 with close on trend side."""
    if df1h is None or len(df1h) < 205 or "close" not in df1h.columns:
        return None
    c = df1h["close"]
    ema50 = c.ewm(span=50, adjust=False).mean().iloc[-2]
    ema200 = c.ewm(span=200, adjust=False).mean().iloc[-2]
    close = c.iloc[-2]
    if any(pd.isna(v) for v in (ema50, ema200, close)):
        return None
    if ema50 > ema200 and close > ema50:
        return "BUY"
    if ema50 < ema200 and close < ema50:
        return "SELL"
    return None


def _check_gbp15_day_pullback(
    df15m: pd.DataFrame,
    df1h: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Optional[TradingSignal]:
    """
    Stage-2 winner (GBP15_PB_DAY): 15M BB-dip pullback + Stochastic cross in
    H1 EMA50>EMA200 trend, only when price sits in the trend-side 40% of the
    day's range so far (trend-day filter). Backtest (research/stage2_round3):
    FULL PF 1.16 / IS 1.02 / OOS 1.41 @0.5p spread, 6.5 trades/month.
    The former Squeeze engine (kept above for baseline reproducibility)
    failed the acceptance gate (FULL PF 0.92) and is no longer emitted.
    """
    if df15m is None or len(df15m) < 35:
        return None
    required = ("atr", "adx", "rsi", "bb_middle", "bb_upper", "bb_lower", "osc_k", "osc_d")
    if not set(required).issubset(df15m.columns):
        return None
    df = _to_naive_utc_index(df15m)
    ts_bar = df.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=21, now_utc=now_utc):
        return None
    t_eval = ts_bar + pd.Timedelta(minutes=15)
    if t_eval.weekday() >= 5:
        return None
    if not (GBPUSD_UTC_START_HOUR <= t_eval.hour < GBPUSD_UTC_END_HOUR):
        return None
    direction = _gbp_htf_trend_strict(df1h)
    if direction is None:
        return None
    r, p = df.iloc[-2], df.iloc[-3]
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in required):
        return None
    if float(r["adx"]) < 18:
        return None
    atr = float(r["atr"])
    if math.isnan(atr) or atr <= 0:
        return None
    sl_pips = max(1.5 * atr / GBPUSD_PIP, 8.0)
    if sl_pips > 30.0:
        return None
    day_df = df[(df.index.date == ts_bar.date()) & (df.index <= ts_bar)]
    if len(day_df) < 4:
        return None
    day_hi, day_lo = float(day_df["high"].max()), float(day_df["low"].min())
    if day_hi <= day_lo:
        return None
    day_pos = (float(r["close"]) - day_lo) / (day_hi - day_lo)

    if direction == "BUY":
        if not (r["close"] > r["open"] and r["rsi"] < 62 and day_pos >= 0.6):
            return None
        dip = min(float(p["low"]), float(r["low"])) <= float(r["bb_middle"]) - 0.35 * (
            float(r["bb_middle"]) - float(r["bb_lower"])
        )
        cross = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"]
        if not (dip and cross):
            return None
    else:
        if not (r["close"] < r["open"] and r["rsi"] > 38 and day_pos <= 0.4):
            return None
        pop = max(float(p["high"]), float(r["high"])) >= float(r["bb_middle"]) + 0.35 * (
            float(r["bb_upper"]) - float(r["bb_middle"])
        )
        cross = p["osc_k"] >= p["osc_d"] and r["osc_k"] < p["osc_d"]
        if not (pop and cross):
            return None

    if abs(live_price - float(r["close"])) > 0.5 * atr:
        return None
    exec_entry = (
        float(ask_price)
        if (direction == "BUY" and ask_price is not None and ask_price > 0)
        else (
            float(bid_price)
            if (direction == "SELL" and bid_price is not None and bid_price > 0)
            else live_price
        )
    )
    sl_dist = sl_pips * GBPUSD_PIP
    tp_dist = 1.5 * sl_dist
    if direction == "BUY":
        sl = round(exec_entry - sl_dist, GBPUSD_DECIMALS)
        tp = round(exec_entry + tp_dist, GBPUSD_DECIMALS)
    else:
        sl = round(exec_entry + sl_dist, GBPUSD_DECIMALS)
        tp = round(exec_entry - tp_dist, GBPUSD_DECIMALS)
    checks = [
        Check("روند کلان 1H پوند", True, "EMA50/EMA200 هم‌راستا ✅", 2.0),
        Check("موقعیت در رنج روز", True, f"موقعیت قیمت در روز: {day_pos:.0%} ✅"),
        Check("پولبک باند بولینگر (15M)", True, "تاچ نیمه پایین/بالای باند ✅"),
        Check("کراس استوکاستیک (15M)", True, f"ADX={float(r['adx']):.1f} | RSI={float(r['rsi']):.1f} ✅"),
    ]
    return TradingSignal(
        direction=direction,
        entry=round(exec_entry, GBPUSD_DECIMALS),
        stop_loss=sl,
        take_profit=tp,
        rr_ratio=1.5,
        win_probability=47.0,
        checks=checks,
        confluence=sum(1 for c in checks if c.passed),
        total_checks=len(checks),
        timeframe="1H + 15M",
        strategy_name="پولبک روزانه پوند (15M)",
        candle_ts=str(ts_bar),
        symbol="GBP/USD",
        decimals=GBPUSD_DECIMALS,
    )


def scan_gbpusd_engines(
    df15m: pd.DataFrame,
    df1h: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Tuple[List[TradingSignal], str, str]:
    """Stage-2 GBP/USD engine: 15M day-filtered pullback. See _check_gbp15_day_pullback."""
    _, trend_text = get_gbpusd_trend_label(df1h)
    sig = _check_gbp15_day_pullback(
        df15m, df1h, live_price, now_utc=now_utc, bid_price=bid_price, ask_price=ask_price
    )
    if sig is not None:
        return [sig], trend_text, "ستاپ پولبک روزانه پوند (15M) آماده شد"
    ts_check = now_utc or datetime.now(timezone.utc)
    if not (GBPUSD_UTC_START_HOUR <= ts_check.hour < GBPUSD_UTC_END_HOUR):
        return [], trend_text, (
            f"خارج از پنجره پوند ({GBPUSD_UTC_START_HOUR:02d}:00-{GBPUSD_UTC_END_HOUR:02d} UTC)"
        )
    return [], trend_text, "منتظر پولبک روزانه پوند (15M) در روز روندی"
