"""
Multi-Timeframe EUR/USD Signal Engine (H1 + 30M) — Trendo ECN calibrated.

Verified with full Bid/Ask spread + $6/lot (0.6 pip) commission:
  1. Asian Trend Breakout (30M, 07:00-11:00 UTC) — 2Y PF 1.35 (+27.95R, Max DD 8.41R)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Dict, List, Optional, Tuple

import pandas as pd

from config import (
    EURUSD_BREAKOUT_END_HOUR,
    EURUSD_COMMISSION_PIPS,
    EURUSD_DAILY_MAX_LOSS_R,
    EURUSD_DECIMALS,
    EURUSD_DEDUP_MINUTES,
    EURUSD_MAX_SAME_DIR_OPEN,
    EURUSD_PIP,
    EURUSD_STATE_FILE,
    EURUSD_STOP_LEVEL_PIPS,
    EURUSD_UTC_END_HOUR,
    EURUSD_UTC_START_HOUR,
    START_HOUR,
    TIMEZONE,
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


def assess_eurusd_portfolio_guard(
    signals: Optional[List[dict]],
    now_utc: Optional[datetime] = None,
    max_same_dir_open: int = EURUSD_MAX_SAME_DIR_OPEN,
    max_daily_loss_r: float = EURUSD_DAILY_MAX_LOSS_R,
    symbol: str = "EUR/USD",
    commission_pips: float = EURUSD_COMMISSION_PIPS,
    pip_size: float = EURUSD_PIP,
) -> Dict[str, object]:
    """
    Evaluate concurrent open exposure per direction and today's realized R for a given FX symbol.
    Includes Trendo round-turn commission when calculating realized session PnL.
    """
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    now_tehran = now.astimezone(TIMEZONE)
    session_anchor = (now_tehran - timedelta(hours=START_HOUR)).date()
    session_start_utc = TIMEZONE.localize(
        datetime(session_anchor.year, session_anchor.month, session_anchor.day, 0, 0, 0)
    ).astimezone(timezone.utc)

    open_counts: Dict[str, int] = {"BUY": 0, "SELL": 0}
    daily_net_r = 0.0
    daily_decided = 0

    for s in (signals or []):
        if s.get("symbol", "XAU/USD") != symbol:
            continue
        raw_ts = s.get("timestamp_utc")
        sig_dt = None
        if raw_ts:
            try:
                sig_dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                if sig_dt.tzinfo is None:
                    sig_dt = sig_dt.replace(tzinfo=timezone.utc)
                sig_dt = sig_dt.astimezone(timezone.utc)
            except ValueError:
                sig_dt = None

        out = s.get("auto_outcome", "OPEN")
        direction = s.get("direction", "")
        if out == "OPEN" and direction in open_counts:
            if sig_dt is None or (now - sig_dt) <= timedelta(hours=24):
                open_counts[direction] += 1
            continue

        if sig_dt is None or sig_dt < session_start_utc or sig_dt > now:
            continue

        entry = float(s.get("entry") or 0.0)
        sl = float(s.get("stop_loss") or 0.0)
        rr = float(s.get("rr_ratio") or 1.5)
        sl_pips = abs(entry - sl) / pip_size if entry > 0 and sl > 0 else 0.0
        comm_pips = float(s.get("commission_pips") if s.get("commission_pips") is not None else commission_pips)
        comm_r = (comm_pips / sl_pips) if sl_pips > 0 else 0.0

        if out == "TP_HIT":
            daily_net_r += rr - comm_r
            daily_decided += 1
        elif out == "SL_HIT":
            daily_net_r -= (1.0 + comm_r)
            daily_decided += 1

    daily_blocked = daily_decided > 0 and daily_net_r <= -max_daily_loss_r
    blocked_dirs = {d for d, cnt in open_counts.items() if cnt >= max_same_dir_open}
    return {
        "open_counts": open_counts,
        "blocked_directions": blocked_dirs,
        "daily_net_r": round(daily_net_r, 2),
        "daily_loss_blocked": daily_blocked,
    }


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
    max_drift_atr: float = 0.6,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Optional[TradingSignal]:
    if math.isnan(atr) or atr <= 0:
        return None
    if abs(live_price - bar_close) > max_drift_atr * atr:
        logger.info(
            f"{strategy_name} skipped: price drifted ({live_price:.5f} vs close {bar_close:.5f}, ATR={atr:.5f})"
        )
        return None

    # Use realistic execution side when BBO is supplied (BUY at Ask, SELL at Bid)
    exec_entry = (
        float(ask_price)
        if (direction == "BUY" and ask_price is not None and ask_price > 0)
        else (
            float(bid_price)
            if (direction == "SELL" and bid_price is not None and bid_price > 0)
            else live_price
        )
    )

    sl_dist = max(sl_mult * atr, min_sl_pips * EURUSD_PIP, EURUSD_STOP_LEVEL_PIPS * EURUSD_PIP)
    tp_dist = max(rr * sl_dist, EURUSD_STOP_LEVEL_PIPS * EURUSD_PIP)
    if direction == "BUY":
        sl = round(exec_entry - sl_dist, EURUSD_DECIMALS)
        tp = round(exec_entry + tp_dist, EURUSD_DECIMALS)
    else:
        sl = round(exec_entry + sl_dist, EURUSD_DECIMALS)
        tp = round(exec_entry - tp_dist, EURUSD_DECIMALS)

    passed = sum(1 for c in checks if c.passed)
    sig = TradingSignal(
        direction=direction,
        entry=round(exec_entry, EURUSD_DECIMALS),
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
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Optional[TradingSignal]:
    """
    Trend-aligned Asian (00:00-07:00 UTC) and optional Pre-NY (08:00-12:00 UTC)
    range breakout on closed bars (iloc[-2] vs iloc[-3]).
    """
    if len(df) < 35 or len(df1h) < 205:
        return None

    df = _to_naive_utc_index(df)
    ts_bar = df.index[-2]
    max_age = tf_minutes + 15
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
    if EURUSD_UTC_START_HOUR <= ts_bar.hour < EURUSD_BREAKOUT_END_HOUR:
        asia = day_df[day_df.index.hour < EURUSD_UTC_START_HOUR]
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
                max_drift_atr=0.6,
                bid_price=bid_price,
                ask_price=ask_price,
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
                max_drift_atr=0.6,
                bid_price=bid_price,
                ask_price=ask_price,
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
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Optional[TradingSignal]:
    """
    Trend + Daily VWAP + EMA20 Pullback aligned with H1 trend.
    """
    if len(df) < 205 or len(df1h) < 205:
        return None

    df = _to_naive_utc_index(df)
    ts_bar = df.index[-2]
    if not _is_candle_fresh(ts_bar, max_age_minutes=tf_minutes + 6, now_utc=now_utc):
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
                max_drift_atr=0.4,
                bid_price=bid_price,
                ask_price=ask_price,
            )

    if bear_htf and (not require_tf_ema200 or r["close"] < r["ema_200"]) and r["close"] < r["open"] and r["rsi"] > 40.0:
        touch_ema = max(r["high"], p["high"]) >= r["ema_20"] - 1.5 * EURUSD_PIP if tf_minutes >= 30 else r["high"] >= r["ema_20"] - 1.5 * EURUSD_PIP
        vwap_ok = r["close"] < r["vwap"]
        st_cross = p["osc_k"] >= p["osc_d"] and r["osc_k"] < p["osc_d"] and r["osc_k"] > 45.0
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
                max_drift_atr=0.4,
                bid_price=bid_price,
                ask_price=ask_price,
            )

    return None


def _gbp_loose_trend(df_gbp1h: Optional[pd.DataFrame]) -> Optional[str]:
    """Loose GBP/USD H1 trend (close & EMA20 vs EMA50) for EUR/USD cross-confirmation."""
    if df_gbp1h is None or len(df_gbp1h) < 60 or "close" not in df_gbp1h.columns:
        return None
    c = df_gbp1h["close"]
    ema20 = c.ewm(span=20, adjust=False).mean().iloc[-2]
    ema50 = c.ewm(span=50, adjust=False).mean().iloc[-2]
    close = c.iloc[-2]
    if any(pd.isna(v) for v in (ema20, ema50, close)):
        return None
    if close > ema50 and ema20 > ema50:
        return "BUY"
    if close < ema50 and ema20 < ema50:
        return "SELL"
    return None


def _check_eurusd_pullback_xcf(
    df30m: pd.DataFrame,
    df1h: pd.DataFrame,
    df_gbp1h: Optional[pd.DataFrame],
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
) -> Optional[TradingSignal]:
    """
    Stage-2 winner (EUR30_PB_XCF): strict H1 trend + 30M EMA20/VWAP pullback
    (_check_vwap_ema_pullback) cross-confirmed by loose GBP/USD H1 trend.
    Backtest (research/stage2_round2): FULL PF 1.14 / IS 1.05 / OOS 1.28 @0.5p
    spread, 3.2 trades/month. The Asian breakout it replaces failed the IS gate.
    """
    gbp_dir = _gbp_loose_trend(df_gbp1h)
    if gbp_dir is None:
        return None
    required_30 = ("ema_20", "ema_200", "vwap", "rsi", "rsi_7", "osc_k", "osc_d", "stoch_k", "stoch_d", "atr", "adx")
    required_1h = ("ema_20", "ema_50", "ema_200")
    if not set(required_30).issubset(df30m.columns) or not set(required_1h).issubset(df1h.columns):
        return None
    sig = _check_vwap_ema_pullback(
        df30m, df1h, live_price, 30, "30M", "پولبک روند (30M) + تأیید پوند",
        8.0, 1.5, True, True, 48.0, now_utc=now_utc, bid_price=bid_price, ask_price=ask_price,
    )
    if sig is None or sig.direction != gbp_dir:
        return None
    return sig


def scan_eurusd_engines(
    df1h: pd.DataFrame,
    df30m: pd.DataFrame,
    df15m: pd.DataFrame,
    df5m: pd.DataFrame,
    live_price: float,
    now_utc: Optional[datetime] = None,
    bid_price: Optional[float] = None,
    ask_price: Optional[float] = None,
    gbp_df1h: Optional[pd.DataFrame] = None,
) -> Tuple[List[TradingSignal], str, str]:
    """
    Evaluate the Stage-2 EUR/USD engine:
      1. 30M trend pullback + VWAP, cross-confirmed by GBP/USD H1 trend (07-16 UTC)
    The former Asian breakout (_check_session_breakout, kept for baseline
    reproducibility) failed the IS/OOS acceptance gate and is no longer emitted.
    (5M VWAP Pullback removed after negative 6-month Trendo ECN backtest.)
    Returns (candidates, htf_text, status_reason).
    """
    _, htf_text = get_eurusd_htf_bias(df1h)
    candidates: List[TradingSignal] = []

    sig_pb = _check_eurusd_pullback_xcf(
        df30m, df1h, gbp_df1h, live_price,
        now_utc=now_utc, bid_price=bid_price, ask_price=ask_price,
    )
    if sig_pb:
        candidates.append(sig_pb)

    if candidates:
        reason = f"{len(candidates)} ستاپ EUR/USD آماده"
    else:
        ts_check = now_utc or datetime.now(timezone.utc)
        if not (EURUSD_UTC_START_HOUR <= ts_check.hour < EURUSD_UTC_END_HOUR):
            reason = f"خارج از پنجره پولبک یورو ({EURUSD_UTC_START_HOUR:02d}:00-{EURUSD_UTC_END_HOUR:02d} UTC)"
        else:
            r1 = df1h.iloc[-2] if len(df1h) >= 2 else None
            r30 = df30m.iloc[-2] if len(df30m) >= 2 else None
            adx_1h = f"{r1['adx']:.1f}" if r1 is not None and "adx" in r1 and not pd.isna(r1["adx"]) else "--"
            adx_30m = f"{r30['adx']:.1f}" if r30 is not None and "adx" in r30 and not pd.isna(r30["adx"]) else "--"
            reason = f"منتظر پولبک روند (30M) با تأیید روند پوند (ADX 1H={adx_1h} | 30M={adx_30m})"

    return candidates, htf_text, reason
