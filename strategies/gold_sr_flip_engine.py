"""
XAU/USD Trendo-Verified Engines (Cand #1 & Cand #2):
  1) Candidate #1 — 1H Market Structure S/R Flip V2 + 4H EMA(50) + RR 3.0 (BE=OFF)
  2) Candidate #2 — 15M Momentum Pullback (EMA50 + VWAP + EMA20) + ADX>=20 + 4H EMA(50) + RR 2.5

Both engines are 100% causal (closed candles only, zero lookahead bias) and run inside
London/NY overlap hours (07:00-16:00 UTC).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import math
from typing import Dict, List, Literal, Optional, Tuple

import numpy as np
import pandas as pd

from config import (
    GOLD_MOM15_MIN_ADX,
    GOLD_MOM15_RR_RATIO,
    GOLD_MOM15_STRATEGY_NAME,
    GOLD_PB_DECIMALS,
    GOLD_SR_FLIP_MIN_ADX,
    GOLD_SR_FLIP_RR_RATIO,
    GOLD_SR_FLIP_STRATEGY_NAME,
)
from strategies.eurusd_engine import _to_naive_utc_index
from strategies.multi_engine import _is_candle_fresh
from strategies.signals import Check, TradingSignal

logger = logging.getLogger(__name__)

GOLD_V2_START_UTC = 7
GOLD_V2_END_UTC = 16


@dataclass
class _SRZone:
    pivot_price: float
    upper: float
    lower: float
    state: Literal["Support", "Resistance", "Flipped_Support", "Flipped_Resistance"]
    flipped_at: int = -1
    active: bool = True


def can_send_gold_v2_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
    cooldown_minutes: int = 30,
) -> Tuple[bool, str]:
    """Per-engine bar dedup and per-engine directional cooldown (never blocks other engines)."""
    now = now_utc or datetime.now(timezone.utc)
    if sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts:
        return False, f"تکراری برای کندل {sig.candle_ts}"

    dir_key = f"{sig.strategy_name}|{sig.direction}"
    last_iso = state.get("last_engine_dir_utc", {}).get(dir_key)
    if last_iso:
        try:
            last_dt = datetime.fromisoformat(last_iso)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            elapsed_min = (now - last_dt).total_seconds() / 60.0
            if elapsed_min < cooldown_minutes:
                return False, f"کول‌داون {cooldown_minutes} دقیقه‌ای {sig.strategy_name} ({elapsed_min:.0f}m)"
        except Exception:
            pass
    return True, ""


def record_gold_v2_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
) -> None:
    now = now_utc or datetime.now(timezone.utc)
    dir_key = f"{sig.strategy_name}|{sig.direction}"
    state.setdefault("last_engine_dir_utc", {})[dir_key] = now.isoformat()
    if sig.candle_ts:
        state.setdefault("last_engine_bar", {})[sig.strategy_name] = sig.candle_ts


def _get_closed_4h_ema50(
    df4h: Optional[pd.DataFrame],
    signal_bar_open_utc: pd.Timestamp,
    lag_minutes: int,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Return (close, ema_50) of the latest strictly CLOSED 4H candle relative to `signal_bar_open_utc`.
    A 4H bar opening at ts_4h closes at ts_4h + 4h <= signal_bar_open + bar_duration.
    For 1H signals: lag_minutes = 180 (3h). For 15m signals: lag_minutes = 225 (3h 45m).
    """
    if df4h is None or len(df4h) < 50 or not {"close", "ema_50"}.issubset(df4h.columns):
        return None, None
    d4 = _to_naive_utc_index(df4h)
    cutoff = signal_bar_open_utc - pd.Timedelta(minutes=lag_minutes)
    closed = d4[d4.index <= cutoff]
    if closed.empty:
        return None, None
    r = closed.iloc[-1]
    c_val, e_val = float(r["close"]), float(r["ema_50"])
    if not (math.isfinite(c_val) and math.isfinite(e_val)):
        return None, None
    return c_val, e_val


def _resolve_market_entry(
    direction: str,
    live_price: float,
    close_px: float,
    atr: float,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Tuple[Optional[float], str]:
    if abs(live_price - close_px) > 0.5 * atr:
        return None, "قیمت پس از کلوز کندل بیش از حد دور شده است (Drift)"
    if direction == "BUY" and ask_price is not None and ask_price > 0:
        return float(ask_price), ""
    if direction == "SELL" and bid_price is not None and bid_price > 0:
        return float(bid_price), ""
    return float(live_price), ""


def scan_gold_sr_flip_1h(
    df1h: pd.DataFrame,
    df4h: Optional[pd.DataFrame],
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
    min_adx: float = GOLD_SR_FLIP_MIN_ADX,
    rr_ratio: float = GOLD_SR_FLIP_RR_RATIO,
) -> Tuple[List[TradingSignal], str]:
    """
    Candidate #1: XAU/USD 1H S/R Flip V2 + 4H EMA(50) + maxSL 2.0*ATR + RR 3.0 (BE=OFF).
    Replays causal zones strictly up to the last CLOSED 1H bar (iloc[-2]).
    """
    req = ("open", "high", "low", "close", "atr", "adx", "ema_50")
    if df1h is None or len(df1h) < 70 or not set(req).issubset(df1h.columns):
        return [], "داده کافی برای استراتژی S/R Flip 1H طلا نیست"

    d1h = _to_naive_utc_index(df1h)
    ts_1h = d1h.index[-2]
    if not _is_candle_fresh(ts_1h, max_age_minutes=95, now_utc=now_utc):
        return [], "کندل 1H طلا برای S/R Flip تازه نیست"
    if ts_1h.weekday() >= 5 or not (GOLD_V2_START_UTC <= ts_1h.hour < GOLD_V2_END_UTC):
        return [], "خارج از سشن مجاز S/R Flip طلا (07-16 UTC)"

    h4_close, h4_ema50 = _get_closed_4h_ema50(df4h, ts_1h, lag_minutes=180)
    if h4_close is None or h4_ema50 is None:
        return [], "روند 4H EMA50 برای S/R Flip طلا آماده نیست"

    # Work strictly on closed bars 0 .. len-2 (exclude live forming bar iloc[-1])
    closed_df = d1h.iloc[:-1]
    opens = closed_df["open"].to_numpy(dtype=float)
    highs = closed_df["high"].to_numpy(dtype=float)
    lows = closed_df["low"].to_numpy(dtype=float)
    closes = closed_df["close"].to_numpy(dtype=float)
    atrs = closed_df["atr"].to_numpy(dtype=float)
    adxs = closed_df["adx"].to_numpy(dtype=float)
    ema50s = closed_df["ema_50"].to_numpy(dtype=float)
    hours = closed_df.index.hour.to_numpy()
    last_idx = len(closed_df) - 1

    # Quick causal 4H alignment lookup across replay window so historical zones consume identically
    d4_naive = _to_naive_utc_index(df4h) if df4h is not None else None
    h4_idx_ns = d4_naive.index.asi8 if d4_naive is not None else None
    h4_c_arr = d4_naive["close"].to_numpy(dtype=float) if d4_naive is not None else None
    h4_e_arr = d4_naive["ema_50"].to_numpy(dtype=float) if d4_naive is not None else None

    n = 5
    zone_half_atr = 0.25
    sl_buf_atr = 0.15
    zones: List[_SRZone] = []
    trigger: Optional[Dict[str, object]] = None

    for t in range(len(closed_df)):
        h_t, l_t, c_t, o_t = highs[t], lows[t], closes[t], opens[t]
        atr_t, adx_t, ema_t = atrs[t], adxs[t], ema50s[t]

        for z in zones:
            if z.active and z.flipped_at >= 0 and (t - z.flipped_at) > 48:
                z.active = False

        in_sess = GOLD_V2_START_UTC <= int(hours[t]) < GOLD_V2_END_UTC
        ready = (
            t >= 55
            and np.isfinite(atr_t) and atr_t > 0
            and np.isfinite(adx_t) and adx_t >= min_adx
            and np.isfinite(ema_t)
            and in_sess
        )
        if ready and h4_idx_ns is not None and h4_c_arr is not None and h4_e_arr is not None:
            if t == last_idx:
                hc, he = h4_close, h4_ema50
            else:
                cut_ns = (closed_df.index[t] - pd.Timedelta(hours=3)).value
                pos4 = int(np.searchsorted(h4_idx_ns, cut_ns, side="right")) - 1
                hc = float(h4_c_arr[pos4]) if pos4 >= 0 else float("nan")
                he = float(h4_e_arr[pos4]) if pos4 >= 0 else float("nan")

            if math.isfinite(hc) and math.isfinite(he):
                body_t = abs(c_t - o_t)
                rng_t = h_t - l_t
                upper_wick = h_t - max(o_t, c_t)
                lower_wick = min(o_t, c_t) - l_t
                body_prev = abs(closes[t - 1] - opens[t - 1])

                is_bull_pin = rng_t > 0 and lower_wick >= 1.5 * body_t and lower_wick > 0 and (c_t - l_t) >= 0.5 * rng_t
                is_bear_pin = rng_t > 0 and upper_wick >= 1.5 * body_t and upper_wick > 0 and (h_t - c_t) >= 0.5 * rng_t
                is_bull_mom = (c_t > o_t) and (body_t >= 1.2 * body_prev) and (c_t > closes[t - 1])
                is_bear_mom = (c_t < o_t) and (body_t >= 1.2 * body_prev) and (c_t < closes[t - 1])

                for z in reversed(zones):
                    if not z.active:
                        continue
                    if z.state == "Flipped_Support" and c_t > ema_t and hc > he:
                        if l_t <= z.upper and c_t >= z.lower:
                            pat = "PinBar" if is_bull_pin else ("Momentum" if is_bull_mom else None)
                            if pat is None:
                                continue
                            sl_px = l_t - sl_buf_atr * atr_t
                            risk = c_t - sl_px
                            if not (0.3 * atr_t <= risk <= 2.0 * atr_t):
                                z.active = False
                                continue
                            z.active = False
                            if t == last_idx:
                                trigger = {
                                    "direction": "BUY", "sl": sl_px, "close": c_t, "atr": atr_t,
                                    "adx": adx_t, "pattern": pat, "zone": z.pivot_price, "hc": hc, "he": he,
                                }
                            break
                    elif z.state == "Flipped_Resistance" and c_t < ema_t and hc < he:
                        if h_t >= z.lower and c_t <= z.upper:
                            pat = "PinBar" if is_bear_pin else ("Momentum" if is_bear_mom else None)
                            if pat is None:
                                continue
                            sl_px = h_t + sl_buf_atr * atr_t
                            risk = sl_px - c_t
                            if not (0.3 * atr_t <= risk <= 2.0 * atr_t):
                                z.active = False
                                continue
                            z.active = False
                            if t == last_idx:
                                trigger = {
                                    "direction": "SELL", "sl": sl_px, "close": c_t, "atr": atr_t,
                                    "adx": adx_t, "pattern": pat, "zone": z.pivot_price, "hc": hc, "he": he,
                                }
                            break

        for z in zones:
            if not z.active:
                continue
            if z.state == "Support" and c_t < z.lower:
                z.state, z.flipped_at = "Flipped_Resistance", t
            elif z.state == "Resistance" and c_t > z.upper:
                z.state, z.flipped_at = "Flipped_Support", t
            elif z.state == "Flipped_Resistance" and c_t > z.upper:
                z.active = False
            elif z.state == "Flipped_Support" and c_t < z.lower:
                z.active = False

        p = t - n
        if p >= n and np.isfinite(atrs[p]) and atrs[p] > 0:
            if highs[p] > np.max(highs[p - n : p]) and highs[p] >= np.max(highs[p + 1 : p + n + 1]):
                px = float(highs[p])
                hf = zone_half_atr * float(atrs[p])
                zones.append(_SRZone(px, px + hf, px - hf, "Resistance"))
            if lows[p] < np.min(lows[p - n : p]) and lows[p] <= np.min(lows[p + 1 : p + n + 1]):
                px = float(lows[p])
                hf = zone_half_atr * float(atrs[p])
                zones.append(_SRZone(px, px + hf, px - hf, "Support"))

    if trigger is None:
        flipped_cnt = sum(1 for z in zones if z.active and z.state.startswith("Flipped_"))
        return [], f"منتظر پولبک تاییدشده به زون S/R Flip (زون فعال: {flipped_cnt})"

    direction = str(trigger["direction"])
    close_px = float(trigger["close"])
    atr_val = float(trigger["atr"])
    sl_px = float(trigger["sl"])
    entry_px, drift_err = _resolve_market_entry(direction, live_price, close_px, atr_val, bid_price, ask_price)
    if entry_px is None:
        return [], drift_err

    risk = (entry_px - sl_px) if direction == "BUY" else (sl_px - entry_px)
    if not (0.3 * atr_val <= risk <= 2.0 * atr_val):
        return [], f"فاصله استاپ لحظه‌ای خارج از باند ATR است (${risk:.2f})"
    tp_px = (entry_px + rr_ratio * risk) if direction == "BUY" else (entry_px - rr_ratio * risk)

    htf_lbl = "صعودی" if direction == "BUY" else "نزولی"
    checks = [
        Check("فیلتر کلان 4H", True, f"4H Close {'>' if direction == 'BUY' else '<'} EMA50 ({htf_lbl}) ✅", 2.0),
        Check("رژیم 1H (ADX/EMA50)", True, f"ADX={float(trigger['adx']):.1f} >= {min_adx:.0f} + EMA50 ✅"),
        Check("پولبک S/R Flip", True, f"زون ${float(trigger['zone']):,.2f} + کندل {trigger['pattern']} ✅"),
        Check("مدیریت ریسک طلا", True, f"SL ${risk:.2f} | RR 1:{rr_ratio:.1f} | BE=OFF ✅"),
    ]
    sig = TradingSignal(
        direction=direction,
        entry=round(entry_px, GOLD_PB_DECIMALS),
        stop_loss=round(sl_px, GOLD_PB_DECIMALS),
        take_profit=round(tp_px, GOLD_PB_DECIMALS),
        rr_ratio=rr_ratio,
        win_probability=31.0,
        checks=checks,
        confluence=len(checks),
        total_checks=len(checks),
        timeframe="1H + 4H EMA50",
        strategy_name=GOLD_SR_FLIP_STRATEGY_NAME,
        candle_ts=str(ts_1h),
        symbol="XAU/USD",
        decimals=GOLD_PB_DECIMALS,
        order_type="MARKET",
    )
    return [sig], f"ستاپ S/R Flip 1H طلا ({direction}) آماده شد"


def scan_gold_mom_15m(
    df15m: pd.DataFrame,
    df4h: Optional[pd.DataFrame],
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
    spread_usd: float = 0.20,
    min_adx: float = GOLD_MOM15_MIN_ADX,
    rr_ratio: float = GOLD_MOM15_RR_RATIO,
) -> Tuple[List[TradingSignal], str]:
    """
    Candidate #2: XAU/USD 15M Momentum Pullback (EMA50 + VWAP + EMA20) + ADX>=20 + 4H EMA50 + RR 2.5.
    Evaluated strictly on the last CLOSED 15M candle (iloc[-2]).
    """
    req = ("open", "high", "low", "close", "ema_20", "ema_50", "vwap", "atr", "adx")
    if df15m is None or len(df15m) < 60 or not set(req).issubset(df15m.columns):
        return [], "داده کافی برای پولبک مومنتوم 15M طلا نیست"

    d15 = _to_naive_utc_index(df15m)
    ts_15 = d15.index[-2]
    if not _is_candle_fresh(ts_15, max_age_minutes=25, now_utc=now_utc):
        return [], "کندل 15M طلا تازه نیست"
    if ts_15.weekday() >= 5 or not (GOLD_V2_START_UTC <= ts_15.hour < GOLD_V2_END_UTC):
        return [], "خارج از سشن مجاز 15M طلا (07-16 UTC)"

    h4_close, h4_ema50 = _get_closed_4h_ema50(df4h, ts_15, lag_minutes=225)
    if h4_close is None or h4_ema50 is None:
        return [], "روند 4H EMA50 برای 15M طلا آماده نیست"

    r = d15.iloc[-2]
    prev = d15.iloc[-3]
    if any(pd.isna(r[c]) for c in req):
        return [], "اندیکاتورهای 15M طلا کامل نیستند"

    o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
    e20, e50, vw = float(r["ema_20"]), float(r["ema_50"]), float(r["vwap"])
    atr, adx = float(r["atr"]), float(r["adx"])
    rng = h - l
    if not (math.isfinite(atr) and atr > 0 and math.isfinite(adx) and rng > 0):
        return [], "ATR/ADX نامعتبر در 15M طلا"
    if adx < min_adx:
        return [], f"رژیم 15M رنج است (ADX={adx:.1f} < {min_adx:.0f})"

    direction: Optional[str] = None
    sl_px = 0.0
    if h4_close > h4_ema50 and c > e50 and c > vw and e20 > e50:
        if l <= e20 + 0.1 * atr and c >= e20 and c > o and (c - l) >= 0.5 * rng:
            direction = "BUY"
            sl_px = min(l, float(prev["low"])) - 0.2 * atr
    elif h4_close < h4_ema50 and c < e50 and c < vw and e20 < e50:
        if h >= e20 - 0.1 * atr and c <= e20 and c < o and (h - c) >= 0.5 * rng:
            direction = "SELL"
            sl_px = max(h, float(prev["high"])) + 0.2 * atr

    if direction is None:
        return [], "منتظر هم‌راستایی 4H و پولبک مومنتوم 15M به EMA20"

    entry_px, drift_err = _resolve_market_entry(direction, live_price, c, atr, bid_price, ask_price)
    if entry_px is None:
        return [], drift_err

    risk = (entry_px - sl_px) if direction == "BUY" else (sl_px - entry_px)
    eff_spread = max(0.0, float(spread_usd or 0.0))
    min_sl_dist = max(eff_spread / 0.08 if eff_spread > 0 else 2.50, 2.50)
    if risk < min_sl_dist or risk > 2.5 * atr:
        return [], f"فاصله SL خارج از باند مجاز است (${risk:.2f})"
    tp_px = (entry_px + rr_ratio * risk) if direction == "BUY" else (entry_px - rr_ratio * risk)

    checks = [
        Check("فیلتر کلان 4H", True, f"4H Close {'>' if direction == 'BUY' else '<'} EMA50 ✅", 2.0),
        Check("رژیم و روند 15M", True, f"ADX={adx:.1f} >= {min_adx:.0f} | EMA20/50 + VWAP ✅"),
        Check("پولبک مومنتوم", True, f"واکنش به EMA20 (${e20:,.2f}) با کندل تایید ✅"),
        Check("مدیریت ریسک طلا", True, f"SL ${risk:.2f} | RR 1:{rr_ratio:.1f} | BE=OFF ✅"),
    ]
    sig = TradingSignal(
        direction=direction,
        entry=round(entry_px, GOLD_PB_DECIMALS),
        stop_loss=round(sl_px, GOLD_PB_DECIMALS),
        take_profit=round(tp_px, GOLD_PB_DECIMALS),
        rr_ratio=rr_ratio,
        win_probability=32.0,
        checks=checks,
        confluence=len(checks),
        total_checks=len(checks),
        timeframe="15M + 4H EMA50",
        strategy_name=GOLD_MOM15_STRATEGY_NAME,
        candle_ts=str(ts_15),
        symbol="XAU/USD",
        decimals=GOLD_PB_DECIMALS,
        order_type="MARKET",
    )
    return [sig], f"ستاپ پولبک مومنتوم 15M طلا ({direction}) آماده شد"
