"""
Multi-Timeframe EUR/USD Signal Engine (H1 + 30M + 15M + 5M).

Backtest-verified engines on OANDA:EURUSD (1.0 pip cost, zero look-ahead):
  1. Asian Trend Breakout (30M)       — 11m test: PF 1.56, WR 53.2% (OOS PF 2.24)
  2. Asian/NY Trend Breakout (15M)    — 3m test: PF 1.52–2.38, WR 52.1–63.0%
  3. Trend + Daily VWAP Pullback (5M) — 1m test: PF 1.77, WR 58.1%, ~1.5/day
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import List, Optional, Tuple

import pandas as pd

from config import (
    EURUSD_DECIMALS,
    EURUSD_DEDUP_MINUTES,
    EURUSD_PIP,
    EURUSD_STATE_FILE,
    EURUSD_UTC_END_HOUR,
    EURUSD_UTC_START_HOUR,
)
from strategies.multi_engine import _is_candle_fresh, load_state, save_state
from strategies.signals import Check, TradingSignal

logger = logging.getLogger(__name__)


def _to_naive_utc_index(df: pd.DataFrame) -> pd.DataFrame:
    if getattr(df.index, "tz", None) is not None:
        out = df.copy()
        out.index = out.index.tz_convert("UTC").tz_localize(None)
        return out
    return df


def get_eurusd_htf_bias(df1h: pd.DataFrame) -> Tuple[Optional[str], str]:
    """
    Evaluate H1 macro trend on last closed candle (iloc[-2]).
    Returns (direction | None, human-readable Persian status).
    """
    if len(df1h) < 205:
        return None, "داده کافی برای روند H1 نیست"

    r1 = df1h.iloc[-2]
    vals = [r1["close"], r1["ema_20"], r1["ema_50"], r1["ema_200"]]
    if any(pd.isna(v) for v in vals):
        return None, "اندیکاتورهای H1 هنوز آماده نیستند"

    bull_50 = r1["close"] > r1["ema_50"] and r1["ema_20"] > r1["ema_50"]
    bear_50 = r1["close"] < r1["ema_50"] and r1["ema_20"] < r1["ema_50"]

    if bull_50 and r1["close"] > r1["ema_200"]:
        return "BUY", "روند H1 یورو/دلار: صعودی هم‌راستا (بالای EMA200) 🟢"
    if bear_50 and r1["close"] < r1["ema_200"]:
        return "SELL", "روند H1 یورو/دلار: نزولی هم‌راستا (زیر EMA200) 🔴"
    if bull_50:
        return "BUY", "روند میان‌مدت H1: صعودی 🟢"
    if bear_50:
        return "SELL", "روند میان‌مدت H1: نزولی 🔴"
    return None, "روند H1 یورو/دلار ناهماهنگ / رنج ⚪"


def can_send_eurusd_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
    cooldown_minutes: int = EURUSD_DEDUP_MINUTES,
) -> Tuple[bool, str]:
    """Check bar dedup, session-once dedup, and same-direction cooldown."""
    now = now_utc or datetime.now(timezone.utc)
    if sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts:
        return False, f"تکراری برای کندل {sig.candle_ts}"

    session_key = getattr(sig, "session_key", "")
    if session_key and session_key in state.get("fired_sessions", []):
        return False, f"سیگنال سشن {session_key} قبلاً صادر شده است"

    last_iso = state.get("last_dir_utc", {}).get(sig.direction)
    if last_iso:
        try:
            last_dt = datetime.fromisoformat(last_iso)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            elapsed_min = (now - last_dt).total_seconds() / 60.0
            if elapsed_min < cooldown_minutes:
                return False, f"کول‌داون {cooldown_minutes} دقیقه‌ای جهت {sig.direction} ({elapsed_min:.0f} دقیقه گذشته)"
        except Exception:
            pass
    return True, ""


def record_eurusd_signal(
    sig: TradingSignal,
    state: dict,
    now_utc: Optional[datetime] = None,
) -> None:
    now = now_utc or datetime.now(timezone.utc)
    state.setdefault("last_dir_utc", {})[sig.direction] = now.isoformat()
    if sig.candle_ts:
        state.setdefault("last_engine_bar", {})[sig.strategy_name] = sig.candle_ts
    session_key = getattr(sig, "session_key", "")
    if session_key:
        sessions = state.setdefault("fired_sessions", [])
        if session_key not in sessions:
            sessions.append(session_key)
        # Keep only recent 40 session keys
        state["fired_sessions"] = sessions[-40:]


def _build_eurusd_signal(
    direction: str,
    live_price: float,
    bar_close: float,
    atr: float,
    sl_mult: float,
    min_sl_pips: float,
    rr: float,
    timeframe: str,
    strategy_name: str,
    candle_ts: str,
    win_prob: float,
    checks: List[Check],
    session_key: str = "",
) -> Optional[TradingSignal]:
    if math.isnan(atr) or atr <= 0:
        return None
    if abs(live_price - bar_close) > 0.6 * atr:
        logger.info(
            f"{strategy_name} skipped: price drifted ({live_price:.5f} vs close {bar_close:.5f}, ATR={atr:.5f})"
        )
        return None

    sl_dist = max(sl_mult * atr, min_sl_pips * EURUSD_PIP)
    if direction == "BUY":
        sl = round(live_price - sl_dist, EURUSD_DECIMALS)
        tp = round(live_price + rr * sl_dist, EURUSD_DECIMALS)
    else:
        sl = round(live_price + sl_dist, EURUSD_DECIMALS)
        tp = round(live_price - rr * sl_dist, EURUSD_DECIMALS)

    passed = sum(1 for c in checks if c.passed)
    sig = TradingSignal(
        direction=direction,
        entry=round(live_price, EURUSD_DECIMALS),
        stop_loss=sl,
        take_profit=tp,
        rr_ratio=round(rr, 2),
        win_probability=win_prob,
        checks=checks,
        confluence=passed,
        total_checks=len(checks),
        timeframe=timeframe,
        strategy_name=strategy_name,
        candle_ts=candle_ts,
        symbol="EUR/USD",
        decimals=EURUSD_DECIMALS,
    )
    sig.session_key = session_key  # type: ignore[attr-defined]
    return sig


def _check_session_breakout(
    df: pd.DataFrame,
    df1h: pd.DataFrame,
    live_price: float,
    tf_minutes: int,
    tf_label: str,
    strat_name: str,
    min_sl_pips: float,
    include_ny: bool,
    win_prob: float,
    now_utc: Optional[datetime] = None,
) -> Optional[TradingSignal]:
    """
    Trend-aligned Asian (00:00-07:00 UTC) and optional Pre-NY (08:00-12:00 UTC)
    range breakout on closed bars (iloc[-2] vs iloc[-3]).
    """
    if len(df) < 35 or len(df1h) < 205:
        return None

    df = _to_naive_utc_index(df)
    ts_bar = df.index[-2]
    max_age = tf_minutes * 2 + 10
    if not _is_candle_fresh(ts_bar, max_age_minutes=max_age, now_utc=now_utc):
        return None

    t_eval = ts_bar + pd.Timedelta(minutes=tf_minutes)
    if t_eval.weekday() >= 5:
        return None

    bar_day = ts_bar.date()
    day_df = df[df.index.date == bar_day]
    r = df.iloc[-2]
    p = df.iloc[-3]
    r1h = df1h.iloc[-2]
    if any(pd.isna(v) for v in (r["atr"], r["adx"], r["vwap"], r1h["ema_50"])):
        return None
    if float(r["adx"]) < 18.0:
        return None

    sessions = []
    if 7 <= ts_bar.hour < 15:
        asia = day_df[day_df.index.hour < 7]
        if len(asia) >= (6 if tf_minutes == 30 else 8):
            sessions.append(("LDN", float(asia["high"].max()), float(asia["low"].min())))
    if include_ny and 12 <= ts_bar.hour < 16:
        preny = day_df[(day_df.index.hour >= 8) & (day_df.index.hour < 12)]
        if len(preny) >= 4:
            sessions.append(("NY", float(preny["high"].max()), float(preny["low"].min())))

    for sess_name, rh, rl in sessions:
        range_pips = (rh - rl) / EURUSD_PIP
        if not (10.0 <= range_pips <= 45.0):
            continue

        if (
            p["close"] <= rh
            and r["close"] > rh + 1.0 * EURUSD_PIP
            and r1h["close"] > r1h["ema_50"]
            and r["close"] > r["vwap"]
        ):
            checks = [
                Check("روند کلان H1", True, "قیمت بالای EMA50 ساعتی ✅", 2.0),
                Check(f"شکست سقف رنج {sess_name}", True, f"کلوز بالای {rh:.5f} (رنج {range_pips:.1f} پیپ) ✅"),
                Check("هم‌راستایی VWAP", True, f"قیمت بالای VWAP ({r['vwap']:.5f}) ✅"),
                Check(f"قدرت روند ADX ({tf_label})", True, f"ADX={r['adx']:.1f} >= 18 ✅"),
            ]
            return _build_eurusd_signal(
                direction="BUY",
                live_price=live_price,
                bar_close=float(r["close"]),
                atr=float(r["atr"]),
                sl_mult=1.6,
                min_sl_pips=min_sl_pips,
                rr=1.6,
                timeframe=f"H1 + {tf_label}",
                strategy_name=strat_name,
                candle_ts=str(ts_bar),
                win_prob=win_prob,
                checks=checks,
                session_key=f"{bar_day}:{sess_name}",
            )

        if (
            p["close"] >= rl
            and r["close"] < rl - 1.0 * EURUSD_PIP
            and r1h["close"] < r1h["ema_50"]
            and r["close"] < r["vwap"]
        ):
            checks = [
                Check("روند کلان H1", True, "قیمت زیر EMA50 ساعتی ✅", 2.0),
                Check(f"شکست کف رنج {sess_name}", True, f"کلوز زیر {rl:.5f} (رنج {range_pips:.1f} پیپ) ✅"),
                Check("هم‌راستایی VWAP", True, f"قیمت زیر VWAP ({r['vwap']:.5f}) ✅"),
                Check(f"قدرت روند ADX ({tf_label})", True, f"ADX={r['adx']:.1f} >= 18 ✅"),
            ]
            return _build_eurusd_signal(
                direction="SELL",
                live_price=live_price,
                bar_close=float(r["close"]),
                atr=float(r["atr"]),
                sl_mult=1.6,
                min_sl_pips=min_sl_pips,
                rr=1.6,
                timeframe=f"H1 + {tf_label}",
                strategy_name=strat_name,
                candle_ts=str(ts_bar),
                win_prob=win_prob,
                checks=checks,
                session_key=f"{bar_day}:{sess_name}",
            )

    return None


def _check_vwap_ema_pullback(
    df: pd.DataFrame,
    df1h: pd.DataFrame,
    live_price: float,
    tf_minutes: int,
    tf_label: str,
    strat_name: str,
    min_sl_pips: float,
    rr: float,
    require_h1_ema200: bool,
    require_tf_ema200: bool,
    win_prob: float,
    now_utc: Optional[datetime] = None,
) -> Optional[TradingSignal]:
    """
    Trend + Daily VWAP + EMA20 Pullback aligned with H1 trend.
    """
    if len(df) < 205 or len(df1h) < 205:
        return None

    df = _to_naive_utc_index(df)
    ts_bar = df.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=tf_minutes * 2 + 10, now_utc=now_utc):
        return None

    t_eval = ts_bar + pd.Timedelta(minutes=tf_minutes)
    if t_eval.weekday() >= 5:
        return None
    if not (EURUSD_UTC_START_HOUR <= t_eval.hour < EURUSD_UTC_END_HOUR):
        return None

    r = df.iloc[-2]
    p = df.iloc[-3]
    r1h = df1h.iloc[-2]

    req = [
        r["atr"], r["adx"], r["ema_20"], r["ema_200"], r["vwap"], r["rsi"], r["rsi_7"],
        r["osc_k"], r["osc_d"], p["osc_k"], p["osc_d"], p["rsi_7"],
        r1h["ema_20"], r1h["ema_50"], r1h["ema_200"],
    ]
    if any(pd.isna(v) for v in req):
        return None
    if float(r["atr"]) < 2.0 * EURUSD_PIP or float(r["adx"]) < 18.0:
        return None

    bull_htf = r1h["close"] > r1h["ema_50"] and r1h["ema_20"] > r1h["ema_50"]
    bear_htf = r1h["close"] < r1h["ema_50"] and r1h["ema_20"] < r1h["ema_50"]
    if require_h1_ema200:
        bull_htf = bull_htf and (r1h["close"] > r1h["ema_200"])
        bear_htf = bear_htf and (r1h["close"] < r1h["ema_200"])

    if bull_htf and (not require_tf_ema200 or r["close"] > r["ema_200"]) and r["close"] > r["open"] and r["rsi"] < 60.0:
        touch_ema = min(r["low"], p["low"]) <= r["ema_20"] + 1.5 * EURUSD_PIP if tf_minutes >= 30 else r["low"] <= r["ema_20"] + 1.5 * EURUSD_PIP
        vwap_ok = r["close"] > r["vwap"]
        st_cross = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"] and r["osc_k"] < 55.0
        r7_turn = p["rsi_7"] < 38.0 and r["rsi_7"] > p["rsi_7"]
        sr_turn = (
            "stoch_k" in df.columns
            and not pd.isna(r["stoch_k"])
            and not pd.isna(p["stoch_k"])
            and p["stoch_k"] <= p["stoch_d"]
            and r["stoch_k"] > r["stoch_d"]
            and r["stoch_k"] < 0.35
        ) if tf_minutes >= 30 else False
        if touch_ema and vwap_ok and (st_cross or r7_turn or sr_turn):
            checks = [
                Check("روند کلان H1", True, "EMA20 > EMA50 هم‌راستا ✅", 2.0),
                Check(f"پولبک EMA20 + VWAP ({tf_label})", True, f"واکنش به EMA20 بالای VWAP ({r['vwap']:.5f}) ✅"),
                Check(f"چرخش مومنتوم ({tf_label})", True, "تقاطع Stoch ✅" if st_cross else f"برگشت RSI(7) از {p['rsi_7']:.1f} ✅"),
                Check(f"قدرت و فیلتر RSI ({tf_label})", True, f"ADX={r['adx']:.1f} | RSI={r['rsi']:.1f} ✅"),
            ]
            return _build_eurusd_signal(
                direction="BUY",
                live_price=live_price,
                bar_close=float(r["close"]),
                atr=float(r["atr"]),
                sl_mult=1.6,
                min_sl_pips=min_sl_pips,
                rr=rr,
                timeframe=f"H1 + {tf_label}",
                strategy_name=strat_name,
                candle_ts=str(ts_bar),
                win_prob=win_prob,
                checks=checks,
            )

    if bear_htf and (not require_tf_ema200 or r["close"] < r["ema_200"]) and r["close"] < r["open"] and r["rsi"] > 40.0:
        touch_ema = max(r["high"], p["high"]) >= r["ema_20"] - 1.5 * EURUSD_PIP if tf_minutes >= 30 else r["high"] >= r["ema_20"] - 1.5 * EURUSD_PIP
        vwap_ok = r["close"] < r["vwap"]
        st_cross = p["osc_k"] >= p["osc_d"] and r["osc_k"] < r["osc_d"] and r["osc_k"] > 45.0
        r7_turn = p["rsi_7"] > 62.0 and r["rsi_7"] < p["rsi_7"]
        sr_turn = (
            "stoch_k" in df.columns
            and not pd.isna(r["stoch_k"])
            and not pd.isna(p["stoch_k"])
            and p["stoch_k"] >= p["stoch_d"]
            and r["stoch_k"] < r["stoch_d"]
            and r["stoch_k"] > 0.65
        ) if tf_minutes >= 30 else False
        if touch_ema and vwap_ok and (st_cross or r7_turn or sr_turn):
            checks = [
                Check("روند کلان H1", True, "EMA20 < EMA50 هم‌راستا ✅", 2.0),
                Check(f"پولبک EMA20 + VWAP ({tf_label})", True, f"واکنش به EMA20 زیر VWAP ({r['vwap']:.5f}) ✅"),
                Check(f"چرخش مومنتوم ({tf_label})", True, "تقاطع نزولی Stoch ✅" if st_cross else f"برگشت RSI(7) از {p['rsi_7']:.1f} ✅"),
                Check(f"قدرت و فیلتر RSI ({tf_label})", True, f"ADX={r['adx']:.1f} | RSI={r['rsi']:.1f} ✅"),
            ]
            return _build_eurusd_signal(
                direction="SELL",
                live_price=live_price,
                bar_close=float(r["close"]),
                atr=float(r["atr"]),
                sl_mult=1.6,
                min_sl_pips=min_sl_pips,
                rr=rr,
                timeframe=f"H1 + {tf_label}",
                strategy_name=strat_name,
                candle_ts=str(ts_bar),
                win_prob=win_prob,
                checks=checks,
            )

    return None


def scan_eurusd_engines(
    df1h: pd.DataFrame,
    df30m: pd.DataFrame,
    df15m: pd.DataFrame,
    df5m: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
) -> Tuple[List[TradingSignal], str, str]:
    """
    Evaluate backtest-verified EUR/USD engines in priority order:
      1. Asian Trend Breakout (30M) — 11m PF 1.56 (OOS PF 2.24)
      2. Trend + Daily VWAP Pullback (5M) — H1 EMA20/50/200 + VWAP + EMA20
    Returns (candidates, htf_text, status_reason).
    """
    _, htf_text = get_eurusd_htf_bias(df1h)
    candidates: List[TradingSignal] = []

    sig_30_bo = _check_session_breakout(
        df30m,
        df1h,
        live_price=live_price,
        tf_minutes=30,
        tf_label="30M",
        strat_name="شکست رنج آسیا (30M)",
        min_sl_pips=8.0,
        include_ny=False,
        win_prob=55.0,
        now_utc=now_utc,
    )
    if sig_30_bo:
        candidates.append(sig_30_bo)

    sig_5_pb = _check_vwap_ema_pullback(
        df5m,
        df1h,
        live_price=live_price,
        tf_minutes=5,
        tf_label="5M",
        strat_name="پولبک روند + VWAP (5M)",
        min_sl_pips=6.0,
        rr=1.5,
        require_h1_ema200=True,
        require_tf_ema200=False,
        win_prob=58.0,
        now_utc=now_utc,
    )
    if sig_5_pb:
        candidates.append(sig_5_pb)

    if candidates:
        reason = f"{len(candidates)} ستاپ EUR/USD آماده"
    else:
        ts_check = now_utc or datetime.now(timezone.utc)
        if not (EURUSD_UTC_START_HOUR <= ts_check.hour < EURUSD_UTC_END_HOUR):
            reason = "خارج از سشن فعال لندن/نیویورک (07:00-16:00 UTC)"
        else:
            r1 = df1h.iloc[-2] if len(df1h) >= 2 else None
            r5 = df5m.iloc[-2] if len(df5m) >= 2 else None
            adx_1h = f"{r1['adx']:.1f}" if r1 is not None and not pd.isna(r1["adx"]) else "--"
            adx_5m = f"{r5['adx']:.1f}" if r5 is not None and not pd.isna(r5["adx"]) else "--"
            reason = f"منتظر شکست رنج یا پولبک روی VWAP/EMA20 (ADX 1H={adx_1h} | 5M={adx_5m})"

    return candidates, htf_text, reason
