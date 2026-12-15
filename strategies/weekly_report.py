"""
Weekly Signal Performance Report & Lot-Size Dollar PnL Simulator.
Summarizes emitted signals for the current trading week (Mon 00:00 UTC -> now),
counts TP / SL / 1R-BE / Open trades, and calculates gross profit, gross loss,
and net USD PnL across 0.01, 0.02, and 0.03 lot sizes.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from config import (
    ENABLE_GOLD_MOM15_SIGNALS,
    ENABLE_GOLD_PB_SIGNALS,
    ENABLE_GOLD_SIGNALS,
    ENABLE_GOLD_SR_FLIP_SIGNALS,
    EURUSD_COMMISSION_PIPS,
    GBPUSD_COMMISSION_PIPS,
    GOLD_PB_COMMISSION_USD,
    START_HOUR,
    TIMEZONE,
)
from data.dashboard_export import _evaluate_open_signals, _load_history, _save_history

logger = logging.getLogger(__name__)

DEFAULT_LOTS: Tuple[float, ...] = (0.01, 0.03, 0.05)


def _norm_report_symbol(sym: Any) -> str:
    s = str(sym or "XAU/USD").strip()
    if s.upper() in ("BTC/USD", "BTCUSD", "BTC/USDT", "BTCUSDT"):
        return "BTCUSD"
    return s


def _default_comm_for_symbol(sym: str) -> float:
    norm = _norm_report_symbol(sym)
    if norm == "GBP/USD":
        return GBPUSD_COMMISSION_PIPS
    if norm == "EUR/USD":
        return EURUSD_COMMISSION_PIPS
    if norm == "BTCUSD":
        return 10.0
    if norm == "XAU/USD":
        return GOLD_PB_COMMISSION_USD
    return 0.0


def _symbol_unit_spec(sym: str, commission_pips: Optional[float] = None) -> tuple[float, float, float]:
    norm = _norm_report_symbol(sym)
    if norm in ("EUR/USD", "GBP/USD"):
        return 0.0001, 10.0, float(commission_pips if commission_pips is not None else 0.0)
    if norm == "BTCUSD":
        return 1.0, 1.0, float(commission_pips if commission_pips is not None else 0.0)
    return 1.0, 100.0, float(commission_pips if commission_pips is not None else 0.0)


def get_trading_session_dt(now: Optional[datetime] = None) -> datetime:
    """
    Anchor a Tehran timestamp to its trading session date (10:00 -> 00:00 next day).
    Any time between 00:00 and 09:59 Tehran belongs to the previous calendar day's session.
    """
    ref = now or datetime.now(TIMEZONE)
    if ref.tzinfo is None:
        ref = TIMEZONE.localize(ref)
    else:
        ref = ref.astimezone(TIMEZONE)
    return ref - timedelta(hours=START_HOUR)


def get_session_window_utc(now: Optional[datetime] = None) -> Tuple[datetime, datetime, str, str]:
    """Return (session_start_utc, now_utc, session_date_key, session_date_label) for a Tehran trading day."""
    ref = now or datetime.now(TIMEZONE)
    if ref.tzinfo is None:
        ref = TIMEZONE.localize(ref)
    else:
        ref = ref.astimezone(TIMEZONE)

    session_dt = get_trading_session_dt(ref)
    session_start_tehran = TIMEZONE.localize(
        datetime(session_dt.year, session_dt.month, session_dt.day, 0, 0, 0)
    )
    return (
        session_start_tehran.astimezone(timezone.utc),
        ref.astimezone(timezone.utc),
        session_dt.strftime("%Y-%m-%d"),
        session_dt.strftime("%d %b %Y"),
    )


def get_week_window_utc(now_utc: Optional[datetime] = None) -> Tuple[datetime, datetime, str]:
    """Return (monday_00_utc, now_utc, iso_week_key) for the active/just-ended trading week."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    iso_year, iso_week, _ = now.isocalendar()
    return week_start, now, f"{iso_year}-W{iso_week:02d}"


def _parse_utc(ts_str: Any) -> Optional[datetime]:
    if not ts_str:
        return None
    try:
        dt = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _compute_period_stats(
    signals: List[dict],
    start_utc: datetime,
    end_utc: datetime,
    symbol: str = "EUR/USD",
    lots: Tuple[float, ...] = DEFAULT_LOTS,
    use_be_outcome: bool = True,
    commission_pips: Optional[float] = None,
    filter_by_symbol: bool = True,
) -> Dict[str, Any]:
    """
    Compute TP/SL/BE/Open counts and dollar PnL per lot size for signals within [start_utc, end_utc].
    Handles FX (1.00 lot = $10/pip), BTCUSD (1.00 lot = $1/$1 move), XAU/USD (1.00 lot = $100/$1),
    and mixed-asset AI batches when filter_by_symbol=False.
    """
    target_sym = _norm_report_symbol(symbol)
    period_sigs: List[dict] = []
    expired_count = 0
    for s in signals:
        if filter_by_symbol and _norm_report_symbol(s.get("symbol", "XAU/USD")) != target_sym:
            continue
        sig_dt = _parse_utc(s.get("timestamp_utc"))
        if sig_dt is None:
            continue
        if start_utc <= sig_dt <= end_utc:
            if s.get("auto_outcome") == "EXPIRED":
                expired_count += 1
                continue
            period_sigs.append(s)

    tp_count = 0
    sl_count = 0
    be_count = 0
    open_count = 0
    raw_tp_count = 0
    raw_sl_count = 0

    gross_profit_pips = 0.0
    gross_loss_pips = 0.0
    total_comm_pips = 0.0
    net_r = 0.0
    sl_mfe_list: List[float] = []
    trade_lines: List[Dict[str, Any]] = []
    lot_accum: Dict[float, Dict[str, float]] = {
        lot: {"profit": 0.0, "loss": 0.0, "comm": 0.0, "net": 0.0} for lot in lots
    }

    for s in period_sigs:
        sig_sym = _norm_report_symbol(s.get("symbol", target_sym))
        pip_size, usd_per_pip_per_lot, default_comm = _symbol_unit_spec(sig_sym, commission_pips)

        entry = float(s.get("entry", 0.0))
        sl = float(s.get("stop_loss", 0.0))
        tp = float(s.get("take_profit", 0.0))
        rr = float(s.get("rr_ratio", 0.0))

        raw_out = s.get("auto_outcome", "OPEN")
        if raw_out == "TP_HIT":
            raw_tp_count += 1
        elif raw_out == "SL_HIT":
            raw_sl_count += 1
            if s.get("max_profit_pips") is not None:
                sl_mfe_list.append(float(s["max_profit_pips"]))

        out = s.get("be_outcome") if (use_be_outcome and s.get("be_outcome")) else raw_out
        tp_pips = abs(tp - entry) / pip_size
        sl_pips = abs(entry - sl) / pip_size
        sig_comm = float(s["commission_pips"]) if s.get("commission_pips") is not None else default_comm
        comm_r = (sig_comm / sl_pips) if sl_pips > 0 else 0.0

        gp_u = 0.0
        gl_u = 0.0
        c_u = 0.0
        if out == "TP_HIT":
            tp_count += 1
            pips = tp_pips - sig_comm
            gp_u = tp_pips
            c_u = sig_comm
            gross_profit_pips += tp_pips
            total_comm_pips += sig_comm
            net_r += (rr if rr > 0 else (tp_pips / sl_pips if sl_pips > 0 else 1.5)) - comm_r
        elif out == "SL_HIT":
            sl_count += 1
            pips = -sl_pips - sig_comm
            gl_u = sl_pips
            c_u = sig_comm
            gross_loss_pips += sl_pips
            total_comm_pips += sig_comm
            net_r -= (1.0 + comm_r)
        elif out == "TIME_EXIT":
            exit_px = float(s.get("exit_price", entry))
            direction = str(s.get("direction", "BUY")).upper()
            raw_pips = ((entry - exit_px) if direction == "SELL" else (exit_px - entry)) / pip_size
            pips = raw_pips - sig_comm
            c_u = sig_comm
            total_comm_pips += sig_comm
            if pips >= 0:
                tp_count += 1
                gp_u = max(0.0, raw_pips)
                gross_profit_pips += gp_u
            else:
                sl_count += 1
                gl_u = max(0.0, -raw_pips)
                gross_loss_pips += gl_u
            net_r += (raw_pips / sl_pips if sl_pips > 0 else 0.0) - comm_r
        elif out == "BE_HIT":
            be_count += 1
            pips = -sig_comm
            c_u = sig_comm
            total_comm_pips += sig_comm
            net_r -= comm_r
        else:
            open_count += 1
            pips = 0.0

        for lot in lots:
            usd_per_u = lot * usd_per_pip_per_lot
            lot_accum[lot]["profit"] += gp_u * usd_per_u
            lot_accum[lot]["loss"] += gl_u * usd_per_u
            lot_accum[lot]["comm"] += c_u * usd_per_u
            lot_accum[lot]["net"] += pips * usd_per_u

        trade_lines.append({
            "signal_num": s.get("signal_num"),
            "symbol": sig_sym,
            "direction": s.get("direction", ""),
            "outcome": out,
            "pips": round(pips, 1),
            "timestamp_tehran": s.get("timestamp_tehran", ""),
        })

    net_pips = gross_profit_pips - gross_loss_pips - total_comm_pips
    decided = tp_count + sl_count
    win_rate = (tp_count / decided * 100.0) if decided > 0 else 0.0

    lot_breakdown: List[Dict[str, Any]] = []
    for lot in lots:
        acc = lot_accum[lot]
        lot_row: Dict[str, Any] = {
            "lot": lot,
            "profit_usd": round(acc["profit"], 2),
            "loss_usd": round(acc["loss"], 2),
            "net_usd": round(acc["net"], 2),
        }
        if acc["comm"] > 0:
            lot_row["commission_usd"] = round(acc["comm"], 2)
        lot_breakdown.append(lot_row)

    avg_sl_mfe_pips = round(sum(sl_mfe_list) / len(sl_mfe_list), 1) if sl_mfe_list else None
    max_sl_mfe_pips = round(max(sl_mfe_list), 1) if sl_mfe_list else None

    return {
        "symbol": symbol,
        "total": len(period_sigs),
        "tp_count": tp_count,
        "sl_count": sl_count,
        "be_count": be_count,
        "open_count": open_count,
        "expired_count": expired_count,
        "unknown_count": be_count + open_count,
        "raw_tp_count": raw_tp_count,
        "raw_sl_count": raw_sl_count,
        "win_rate": round(win_rate, 1),
        "gross_profit_pips": round(gross_profit_pips, 1),
        "gross_loss_pips": round(gross_loss_pips, 1),
        "net_pips": round(net_pips, 1),
        "net_r": round(net_r, 2),
        "avg_sl_mfe_pips": avg_sl_mfe_pips,
        "max_sl_mfe_pips": max_sl_mfe_pips,
        "lot_breakdown": lot_breakdown,
        "trades": trade_lines,
    }


def compute_daily_stats(
    signals: List[dict],
    symbol: str = "EUR/USD",
    lots: Tuple[float, ...] = DEFAULT_LOTS,
    now: Optional[datetime] = None,
    use_be_outcome: bool = True,
    commission_pips: Optional[float] = None,
    filter_by_symbol: bool = True,
) -> Dict[str, Any]:
    """Compute daily TP/SL/unknown counts and lot-size USD PnL for the active/just-ended Tehran session."""
    start_utc, end_utc, session_key, session_label = get_session_window_utc(now)
    stats = _compute_period_stats(
        signals,
        start_utc=start_utc,
        end_utc=end_utc,
        symbol=symbol,
        lots=lots,
        use_be_outcome=use_be_outcome,
        commission_pips=commission_pips,
        filter_by_symbol=filter_by_symbol,
    )
    stats["session_date"] = session_key
    stats["date_label"] = session_label
    return stats


def compute_weekly_stats(
    signals: List[dict],
    symbol: str = "EUR/USD",
    lots: Tuple[float, ...] = DEFAULT_LOTS,
    now_utc: Optional[datetime] = None,
    use_be_outcome: bool = True,
    commission_pips: Optional[float] = None,
    filter_by_symbol: bool = True,
) -> Dict[str, Any]:
    """Compute weekly TP/SL/BE/Open counts and dollar PnL per lot size."""
    week_start, now, week_key = get_week_window_utc(now_utc)
    stats = _compute_period_stats(
        signals,
        start_utc=week_start,
        end_utc=now,
        symbol=symbol,
        lots=lots,
        use_be_outcome=use_be_outcome,
        commission_pips=commission_pips,
        filter_by_symbol=filter_by_symbol,
    )
    start_tehran_dt = week_start.astimezone(TIMEZONE)
    end_tehran_dt = now.astimezone(TIMEZONE)
    stats["week_key"] = week_key
    stats["start_tehran"] = start_tehran_dt.strftime("%Y/%m/%d")
    stats["end_tehran"] = end_tehran_dt.strftime("%Y/%m/%d")
    stats["date_range_label"] = f"{start_tehran_dt.strftime('%d %b')} - {end_tehran_dt.strftime('%d %b %Y')}"
    return stats


def _history_key_for_symbol(symbol: str) -> str:
    norm = _norm_report_symbol(symbol)
    if norm == "GBP/USD":
        return "gbpusd_signals"
    if norm == "BTCUSD":
        return "btcusd_signals"
    if norm == "XAU/USD" and (ENABLE_GOLD_PB_SIGNALS or ENABLE_GOLD_SR_FLIP_SIGNALS or ENABLE_GOLD_MOM15_SIGNALS) and not ENABLE_GOLD_SIGNALS:
        return "xauusd_signals"
    if norm == "AI":
        return "ai_signals"
    return "signals"


def _refresh_history_signals(symbol: str, df5m: Optional[pd.DataFrame]) -> List[dict]:
    history = _load_history()
    sig_key = _history_key_for_symbol(symbol)
    signals = history.get(sig_key, [])
    if df5m is not None and not df5m.empty and signals:
        target = _norm_report_symbol(symbol)
        _evaluate_open_signals(signals, df5m, active_symbol=target)
        history[sig_key] = signals
        _save_history(history)
    return signals


def generate_live_daily_stats(
    symbol: str = "EUR/USD",
    df5m: Optional[pd.DataFrame] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Load persisted signal history, refresh open outcomes if df5m is supplied, and return daily stats."""
    signals = _refresh_history_signals(symbol=symbol, df5m=df5m)
    norm = _norm_report_symbol(symbol)
    comm = _default_comm_for_symbol(norm)
    use_be = norm not in ("BTCUSD", "XAU/USD")
    return compute_daily_stats(signals, symbol=norm, now=now, use_be_outcome=use_be, commission_pips=comm)


def generate_live_weekly_stats(
    symbol: str = "EUR/USD",
    df5m: Optional[pd.DataFrame] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Load persisted signal history, refresh open outcomes if df5m is supplied, and return weekly stats."""
    signals = _refresh_history_signals(symbol=symbol, df5m=df5m)
    norm = _norm_report_symbol(symbol)
    comm = _default_comm_for_symbol(norm)
    use_be = norm not in ("BTCUSD", "XAU/USD")
    return compute_weekly_stats(signals, symbol=norm, now_utc=now_utc, use_be_outcome=use_be, commission_pips=comm)


def generate_live_ai_stats(
    eval_5m_map: Optional[Dict[str, Optional[pd.DataFrame]]] = None,
    now: Optional[datetime] = None,
    now_utc: Optional[datetime] = None,
    weekly: bool = False,
) -> Dict[str, Any]:
    """Compute daily or weekly stats across mixed-symbol AI Price-Action signals."""
    history = _load_history()
    signals = history.get("ai_signals", []) or []
    if eval_5m_map and signals:
        changed = False
        for sym_label, df5 in eval_5m_map.items():
            if df5 is not None and not df5.empty:
                _evaluate_open_signals(signals, df5, active_symbol=sym_label)
                changed = True
        if changed:
            history["ai_signals"] = signals
            _save_history(history)
    if weekly:
        return compute_weekly_stats(
            signals, symbol="AI", now_utc=now_utc, use_be_outcome=False, filter_by_symbol=False
        )
    return compute_daily_stats(
        signals, symbol="AI", now=now, use_be_outcome=False, filter_by_symbol=False
    )


def should_send_weekly_report(state: dict, now_utc: Optional[datetime] = None) -> bool:
    """Return True if the weekly report has not yet been sent for the current ISO week."""
    _, _, week_key = get_week_window_utc(now_utc)
    return state.get("last_weekly_report_week") != week_key


def mark_weekly_report_sent(state: dict, now_utc: Optional[datetime] = None) -> None:
    _, _, week_key = get_week_window_utc(now_utc)
    state["last_weekly_report_week"] = week_key
