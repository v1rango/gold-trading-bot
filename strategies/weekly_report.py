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

from config import TIMEZONE
from data.dashboard_export import _evaluate_open_signals, _load_history, _save_history

logger = logging.getLogger(__name__)

DEFAULT_LOTS: Tuple[float, ...] = (0.01, 0.02, 0.03)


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


def compute_weekly_stats(
    signals: List[dict],
    symbol: str = "EUR/USD",
    lots: Tuple[float, ...] = DEFAULT_LOTS,
    now_utc: Optional[datetime] = None,
    use_be_outcome: bool = True,
) -> Dict[str, Any]:
    """
    Compute weekly TP/SL/BE/Open counts and dollar PnL per lot size.
    On EUR/USD: 1.00 lot = $10/pip -> 0.01 lot = $0.10/pip.
    On XAU/USD: 1.00 lot = $100 per $1 move -> 0.01 lot = $1.00 per $1 move.
    """
    week_start, now, week_key = get_week_window_utc(now_utc)
    is_fx = symbol == "EUR/USD"
    pip_size = 0.0001 if is_fx else 1.0
    usd_per_pip_per_lot = 10.0 if is_fx else 100.0

    weekly_sigs: List[dict] = []
    for s in signals:
        if s.get("symbol", "XAU/USD") != symbol:
            continue
        sig_dt = _parse_utc(s.get("timestamp_utc"))
        if sig_dt is None:
            continue
        if week_start <= sig_dt <= now:
            weekly_sigs.append(s)

    tp_count = 0
    sl_count = 0
    be_count = 0
    open_count = 0
    raw_tp_count = 0
    raw_sl_count = 0

    gross_profit_pips = 0.0
    gross_loss_pips = 0.0
    net_r = 0.0
    sl_mfe_list: List[float] = []
    trade_lines: List[Dict[str, Any]] = []

    for s in weekly_sigs:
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

        if out == "TP_HIT":
            tp_count += 1
            pips = tp_pips
            gross_profit_pips += tp_pips
            net_r += rr if rr > 0 else (tp_pips / sl_pips if sl_pips > 0 else 1.5)
        elif out == "SL_HIT":
            sl_count += 1
            pips = -sl_pips
            gross_loss_pips += sl_pips
            net_r -= 1.0
        elif out == "BE_HIT":
            be_count += 1
            pips = 0.0
        else:
            open_count += 1
            pips = 0.0

        trade_lines.append({
            "signal_num": s.get("signal_num"),
            "direction": s.get("direction", ""),
            "outcome": out,
            "pips": round(pips, 1),
            "timestamp_tehran": s.get("timestamp_tehran", ""),
        })

    net_pips = gross_profit_pips - gross_loss_pips
    decided = tp_count + sl_count
    win_rate = (tp_count / decided * 100.0) if decided > 0 else 0.0

    lot_breakdown: List[Dict[str, Any]] = []
    for lot in lots:
        usd_per_pip = lot * usd_per_pip_per_lot
        profit_usd = round(gross_profit_pips * usd_per_pip, 2)
        loss_usd = round(gross_loss_pips * usd_per_pip, 2)
        net_usd = round(net_pips * usd_per_pip, 2)
        lot_breakdown.append({
            "lot": lot,
            "profit_usd": profit_usd,
            "loss_usd": loss_usd,
            "net_usd": net_usd,
        })

    start_tehran = week_start.astimezone(TIMEZONE).strftime("%Y/%m/%d")
    end_tehran = now.astimezone(TIMEZONE).strftime("%Y/%m/%d")

    avg_sl_mfe_pips = round(sum(sl_mfe_list) / len(sl_mfe_list), 1) if sl_mfe_list else None
    max_sl_mfe_pips = round(max(sl_mfe_list), 1) if sl_mfe_list else None

    return {
        "symbol": symbol,
        "week_key": week_key,
        "start_tehran": start_tehran,
        "end_tehran": end_tehran,
        "total": len(weekly_sigs),
        "tp_count": tp_count,
        "sl_count": sl_count,
        "be_count": be_count,
        "open_count": open_count,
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


def generate_live_weekly_stats(
    symbol: str = "EUR/USD",
    df5m: Optional[pd.DataFrame] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Load persisted signal history, refresh open outcomes if df5m is supplied, and return weekly stats."""
    history = _load_history()
    signals = history.get("signals", [])
    if df5m is not None and not df5m.empty and signals:
        _evaluate_open_signals(signals, df5m, active_symbol=symbol)
        history["signals"] = signals
        _save_history(history)
    return compute_weekly_stats(signals, symbol=symbol, now_utc=now_utc)


def should_send_weekly_report(state: dict, now_utc: Optional[datetime] = None) -> bool:
    """Return True if the weekly report has not yet been sent for the current ISO week."""
    _, _, week_key = get_week_window_utc(now_utc)
    return state.get("last_weekly_report_week") != week_key


def mark_weekly_report_sent(state: dict, now_utc: Optional[datetime] = None) -> None:
    _, _, week_key = get_week_window_utc(now_utc)
    state["last_weekly_report_week"] = week_key
