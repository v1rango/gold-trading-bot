"""
Exports real-time market snapshot, bot signal history, auto TP/SL checks,
and weekly USD economic calendar to `dashboard/data/dashboard_data.json`
for the GitHub Pages trading dashboard.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional

import pandas as pd
import requests

from config import (
    EURUSD_BROKER_NAME,
    EURUSD_COMMISSION_PIPS,
    EURUSD_SYMBOL,
    GBPUSD_COMMISSION_PIPS,
    GBPUSD_STRATEGY_NAME,
    GBPUSD_SYMBOL,
    GOLD_PB_COMMISSION_USD,
    GOLD_PB_STRATEGY_NAME,
    TIMEZONE,
)
from data.mongo_store import (
    is_mongo_enabled,
    mongo_load_history,
    mongo_load_indices_snapshot,
    mongo_save_history,
)

logger = logging.getLogger("dashboard_export")

FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
HISTORY_FILE = "dashboard_history.json"
OUTPUT_JSON_PATH = Path("dashboard") / "data" / "dashboard_data.json"
MAX_SIGNALS_KEEP = 80


def _safe_float(val: Any, digits: int = 2) -> Optional[float]:
    try:
        if val is None or pd.isna(val):
            return None
        return round(float(val), digits)
    except Exception:
        return None


def is_retired_eurusd_5m_signal(sig: Any) -> bool:
    """Return True for retired EUR/USD 5M VWAP pullback records (never affects US30)."""
    if not isinstance(sig, dict):
        return False
    if sig.get("symbol", "EUR/USD") != "EUR/USD":
        return False
    tf = str(sig.get("timeframe", "")).upper()
    name = str(sig.get("strategy_name", "")).upper()
    return "5M" in tf or "5M" in name or "VWAP" in name


def _load_local_history() -> Optional[Dict[str, Any]]:
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                raw_sigs = data.get("signals", [])
                data["signals"] = [s for s in raw_sigs if not is_retired_eurusd_5m_signal(s)]
                data.setdefault("gbpusd_signals", [])
                data.setdefault("btcusd_signals", [])
                data.setdefault("xauusd_signals", [])
                data.setdefault("ai_signals", [])
                data.setdefault("news", [])
                data.setdefault("news_updated_utc", "")
                data.setdefault("market", {})
                data.setdefault("gbpusd_market", {})
                data.setdefault("btcusd_market", {})
                data.setdefault("xauusd_market", {})
                return data
        except Exception as e:
            logger.warning(f"Failed to read {HISTORY_FILE}: {e}")
    return None


def _load_history() -> Dict[str, Any]:
    if is_mongo_enabled():
        remote = mongo_load_history()
        if remote is not None:
            remote["signals"] = [s for s in remote.get("signals", []) if not is_retired_eurusd_5m_signal(s)]
            remote.setdefault("gbpusd_signals", [])
            remote.setdefault("btcusd_signals", [])
            remote.setdefault("xauusd_signals", [])
            remote.setdefault("ai_signals", [])
            remote.setdefault("gbpusd_market", {})
            remote.setdefault("btcusd_market", {})
            remote.setdefault("xauusd_market", {})
            return remote
        local_seed = _load_local_history()
        if local_seed is not None and (
            local_seed.get("signals")
            or local_seed.get("gbpusd_signals")
            or local_seed.get("btcusd_signals")
            or local_seed.get("xauusd_signals")
            or local_seed.get("ai_signals")
            or local_seed.get("news")
            or local_seed.get("market")
        ):
            if mongo_save_history(local_seed):
                logger.info(f"Migrated local {HISTORY_FILE} ({len(local_seed.get('signals', []))} signals) to MongoDB.")
            return local_seed

    local_data = _load_local_history()
    if local_data is not None:
        return local_data
    return {
        "signals": [],
        "gbpusd_signals": [],
        "btcusd_signals": [],
        "xauusd_signals": [],
        "ai_signals": [],
        "news": [],
        "news_updated_utc": "",
        "market": {},
        "gbpusd_market": {},
        "btcusd_market": {},
        "xauusd_market": {},
    }


def _atomic_json_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".dash_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _save_history(history: Dict[str, Any]) -> None:
    try:
        _atomic_json_write(Path(HISTORY_FILE), history)
    except Exception as e:
        logger.warning(f"Failed to write {HISTORY_FILE}: {e}")
    if is_mongo_enabled():
        mongo_save_history(history)


def _fetch_economic_news(existing_news: Optional[List[dict]] = None) -> List[dict]:
    """Fetch weekly USD High/Medium impact calendar from ForexFactory JSON."""
    now_tehran = datetime.now(TIMEZONE)
    today_tehran = now_tehran.strftime("%Y-%m-%d")

    try:
        r = requests.get(
            FF_CALENDAR_URL,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        r.raise_for_status()
        raw_events = r.json()
        if not isinstance(raw_events, list):
            raise ValueError("Unexpected calendar payload")

        parsed: List[dict] = []
        for ev in raw_events:
            country = str(ev.get("country", "")).upper()
            impact = str(ev.get("impact", "")).strip()
            if country not in ("USD", "EUR", "GBP") or impact not in ("High", "Medium"):
                continue

            date_raw = ev.get("date", "")
            dt_tehran = None
            tehran_time = "--:--"
            tehran_date = ""
            iso_utc = ""
            is_past = False
            is_today = False

            if date_raw:
                try:
                    dt = datetime.fromisoformat(str(date_raw))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    dt_tehran = dt.astimezone(TIMEZONE)
                    tehran_time = dt_tehran.strftime("%H:%M")
                    tehran_date = dt_tehran.strftime("%Y-%m-%d")
                    iso_utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    is_today = tehran_date == today_tehran
                    is_past = dt_tehran < now_tehran
                except Exception:
                    pass

            parsed.append({
                "title": str(ev.get("title", "")).strip(),
                "country": country,
                "impact": impact,
                "date_utc": iso_utc,
                "tehran_date": tehran_date,
                "tehran_time": tehran_time,
                "is_today": is_today,
                "is_past": is_past,
                "forecast": str(ev.get("forecast") or "").strip(),
                "previous": str(ev.get("previous") or "").strip(),
                "actual": str(ev.get("actual") or "").strip(),
            })

        parsed.sort(key=lambda x: x.get("date_utc") or "")
        return parsed
    except Exception as e:
        logger.warning(f"Economic calendar fetch failed (using cached): {e}")
        # Refresh dynamic is_today / is_past flags on cached events
        fallback = existing_news or []
        for item in fallback:
            if item.get("date_utc"):
                try:
                    dt = datetime.fromisoformat(item["date_utc"].replace("Z", "+00:00"))
                    dt_tehran = dt.astimezone(TIMEZONE)
                    item["is_today"] = dt_tehran.strftime("%Y-%m-%d") == today_tehran
                    item["is_past"] = dt_tehran < now_tehran
                except Exception:
                    pass
        return fallback


def _extract_tf_snapshot(df: Optional[pd.DataFrame], price_decimals: int = 2) -> Dict[str, Any]:
    if df is None or df.empty:
        return {}
    row = df.iloc[-1]
    return {
        "close": _safe_float(row.get("close"), price_decimals),
        "rsi": _safe_float(row.get("rsi"), 1),
        "rsi_7": _safe_float(row.get("rsi_7"), 1),
        "ema_20": _safe_float(row.get("ema_20"), price_decimals),
        "ema_50": _safe_float(row.get("ema_50"), price_decimals),
        "ema_200": _safe_float(row.get("ema_200"), price_decimals),
        "atr": _safe_float(row.get("atr"), price_decimals),
        "adx": _safe_float(row.get("adx"), 1),
        "osc_k": _safe_float(row.get("osc_k"), 1),
        "osc_d": _safe_float(row.get("osc_d"), 1),
        "bb_upper": _safe_float(row.get("bb_upper"), price_decimals),
        "bb_lower": _safe_float(row.get("bb_lower"), price_decimals),
        "vwap": _safe_float(row.get("vwap"), price_decimals),
        "macd_hist": _safe_float(row.get("macd_hist"), 5 if price_decimals >= 4 else 3),
    }


def _to_naive_utc(ts: Any) -> Optional[pd.Timestamp]:
    try:
        t = pd.Timestamp(ts)
        if t.tzinfo is not None:
            t = t.tz_convert("UTC").tz_localize(None)
        return t
    except Exception:
        return None


def _replay_signal_bars(
    sub: pd.DataFrame,
    entry: float,
    sl: float,
    tp: float,
    direction: str,
    risk_dist: float,
    be_1r: float,
    pip_size: float,
    initial_hit_1r: bool,
    initial_be_outcome: str,
    initial_outcome: str,
    max_fav_pips: float,
    max_adv_pips: float,
    spread_pips: float = 0.0,
) -> tuple[str, str, bool, float, float]:
    """Chronologically replay 5m bars using realistic Bid/Ask exits to compute outcome, be_outcome, MFE, MAE."""
    outcome = initial_outcome
    be_outcome = initial_be_outcome
    hit_1r = initial_hit_1r
    spread_offset = max(0.0, float(spread_pips or 0.0)) * pip_size

    for _, bar in sub.iterrows():
        hi = float(bar["high"])
        lo = float(bar["low"])
        if direction == "BUY":
            if be_outcome == "OPEN" and hit_1r and lo <= entry:
                be_outcome = "BE_HIT"
            if lo <= sl:
                max_adv_pips = max(max_adv_pips, risk_dist / pip_size)
                outcome = "SL_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "SL_HIT"
                break
            fav_price = min(hi, tp) if hi >= tp else hi
            if fav_price > entry:
                max_fav_pips = max(max_fav_pips, (fav_price - entry) / pip_size)
            if lo < entry:
                max_adv_pips = max(max_adv_pips, (entry - lo) / pip_size)
            if hi >= tp:
                outcome = "TP_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "TP_HIT"
                break
            if risk_dist > 0 and hi >= be_1r:
                hit_1r = True
        elif direction == "SELL":
            ask_hi = hi + spread_offset
            ask_lo = lo + spread_offset
            if be_outcome == "OPEN" and hit_1r and ask_hi >= entry:
                be_outcome = "BE_HIT"
            if ask_hi >= sl:
                max_adv_pips = max(max_adv_pips, risk_dist / pip_size)
                outcome = "SL_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "SL_HIT"
                break
            fav_price = max(ask_lo, tp) if ask_lo <= tp else ask_lo
            if fav_price < entry:
                max_fav_pips = max(max_fav_pips, (entry - fav_price) / pip_size)
            if ask_hi > entry:
                max_adv_pips = max(max_adv_pips, (ask_hi - entry) / pip_size)
            if ask_lo <= tp:
                outcome = "TP_HIT"
                if be_outcome == "OPEN":
                    be_outcome = "TP_HIT"
                break
            if risk_dist > 0 and ask_lo <= be_1r:
                hit_1r = True

    return outcome, be_outcome, hit_1r, max_fav_pips, max_adv_pips


def _flat_tehran_deadline_utc(anchor_utc: pd.Timestamp) -> pd.Timestamp:
    """23:55 Asia/Tehran on the entry day (or next day if >=23:55 Tehran), returned as naive UTC."""
    tehran = anchor_utc.tz_localize("UTC").tz_convert(TIMEZONE)
    flat_t = tehran.replace(hour=23, minute=55, second=0, microsecond=0)
    if flat_t <= tehran:
        flat_t = flat_t + pd.Timedelta(days=1)
    return flat_t.tz_convert("UTC").tz_localize(None)


def _evaluate_open_signals(
    signals: List[dict],
    df5m: Optional[pd.DataFrame],
    active_symbol: Optional[str] = None,
) -> List[dict]:
    """
    Check 5m OHLC candles since each signal to detect LIMIT fill/expiry, TP_HIT, SL_HIT, TIME_EXIT, or 1R breakeven.
    Also records `be_outcome` (simulating SL moved to entry after +1R) for reporting.
    Returns newly triggered lifecycle events for open signals only.
    """
    events: List[dict] = []
    if df5m is None or df5m.empty or not signals:
        return events

    df_eval = df5m.copy()
    idx_utc = [_to_naive_utc(i) for i in df_eval.index]
    df_eval["_utc"] = idx_utc
    df_eval = df_eval.sort_values("_utc")
    last_bar_utc = df_eval["_utc"].iloc[-1]

    for sig in signals:
        if active_symbol is not None and sig.get("symbol", "XAU/USD") != active_symbol:
            continue
        sig_utc = _to_naive_utc(sig.get("timestamp_utc"))
        if sig_utc is None:
            if sig.get("auto_outcome") in ("TP_HIT", "SL_HIT"):
                sig.setdefault("be_outcome", sig["auto_outcome"])
            continue

        # Only examine 5m candles whose bar open time is at or after signal emission
        sub = df_eval[df_eval["_utc"] >= sig_utc]
        covers_from_entry = (not sub.empty) and (sub.iloc[0]["_utc"] <= sig_utc + pd.Timedelta(minutes=10))

        if sig.get("auto_outcome") in ("TIME_EXIT", "EXPIRED"):
            sig.setdefault("be_outcome", sig["auto_outcome"])
            continue

        if sig.get("auto_outcome") in ("TP_HIT", "SL_HIT"):
            sig.setdefault("be_outcome", sig["auto_outcome"])
            # One-time self-heal for signals falsely marked BE_HIT by the pre-fix replay bug
            if (
                sig.get("be_outcome") == "BE_HIT"
                and not sig.get("be_verified_v2")
                and covers_from_entry
            ):
                entry = float(sig.get("entry", 0.0))
                tp = float(sig["take_profit"])
                sl = float(sig["stop_loss"])
                direction = sig.get("direction")
                risk_dist = abs(entry - sl)
                be_1r = (entry + risk_dist) if direction == "BUY" else (entry - risk_dist)
                is_fx = sig.get("symbol", "XAU/USD") in ("EUR/USD", "GBP/USD") or int(sig.get("decimals", 2)) >= 4
                pip_size = 0.0001 if is_fx else 1.0
                _, fixed_be, _, _, _ = _replay_signal_bars(
                    sub, entry, sl, tp, direction, risk_dist, be_1r, pip_size,
                    initial_hit_1r=False,
                    initial_be_outcome="OPEN",
                    initial_outcome="OPEN",
                    max_fav_pips=float(sig.get("max_profit_pips") or 0.0),
                    max_adv_pips=float(sig.get("max_dd_pips") or 0.0),
                )
                sig["be_outcome"] = fixed_be
                sig["be_verified_v2"] = True
            continue

        if sub.empty:
            continue

        entry = float(sig.get("entry", 0.0))
        tp = float(sig["take_profit"])
        sl = float(sig["stop_loss"])
        direction = sig.get("direction")
        risk_dist = abs(entry - sl)
        be_1r = (entry + risk_dist) if direction == "BUY" else (entry - risk_dist)
        is_fx = sig.get("symbol", "XAU/USD") in ("EUR/USD", "GBP/USD") or int(sig.get("decimals", 2)) >= 4
        pip_size = 0.0001 if is_fx else 1.0
        sig_spread_pips = float(sig.get("spread_pips") or 0.0)
        spread_offset = max(0.0, sig_spread_pips) * pip_size

        # Handle LIMIT order pending -> filled / expired lifecycle before SL/TP tracking
        anchor_utc = sig_utc
        if str(sig.get("order_type", "MARKET")).upper() == "LIMIT":
            if sig.get("limit_status", "PENDING") != "FILLED":
                expires_utc = _to_naive_utc(sig.get("expires_utc")) or (sig_utc + pd.Timedelta(minutes=30))
                fill_utc = None
                expired = False
                for _, bar in sub.iterrows():
                    b_utc = bar["_utc"]
                    if b_utc >= expires_utc:
                        expired = True
                        break
                    hi, lo = float(bar["high"]), float(bar["low"])
                    if direction == "BUY":
                        if hi >= tp:
                            expired = True
                            break
                        if lo + spread_offset <= entry:
                            fill_utc = b_utc
                            break
                    elif direction == "SELL":
                        if lo + spread_offset <= tp:
                            expired = True
                            break
                        if hi >= entry:
                            fill_utc = b_utc
                            break
                if expired or (fill_utc is None and last_bar_utc >= expires_utc):
                    sig["limit_status"] = "EXPIRED"
                    sig["auto_outcome"] = "EXPIRED"
                    sig["be_outcome"] = "EXPIRED"
                    events.append({"type": "LIMIT_EXPIRED", "signal": dict(sig)})
                    continue
                if fill_utc is None:
                    continue
                sig["limit_status"] = "FILLED"
                sig["filled_at_utc"] = fill_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                events.append({"type": "LIMIT_FILLED", "signal": dict(sig)})
                anchor_utc = fill_utc
                sub = df_eval[df_eval["_utc"] >= fill_utc]
            else:
                fill_utc = _to_naive_utc(sig.get("filled_at_utc")) or sig_utc
                anchor_utc = fill_utc
                sub = df_eval[df_eval["_utc"] >= fill_utc]
                covers_from_entry = (not sub.empty) and (sub.iloc[0]["_utc"] <= fill_utc + pd.Timedelta(minutes=10))

        flat_after = pd.DataFrame()
        sub_replay = sub
        if sig.get("intraday_flat"):
            flat_utc = _flat_tehran_deadline_utc(anchor_utc)
            flat_after = sub[sub["_utc"] >= flat_utc]
            sub_replay = sub[sub["_utc"] < flat_utc]

        max_fav_pips = float(sig.get("max_profit_pips") or 0.0)
        max_adv_pips = float(sig.get("max_dd_pips") or 0.0)

        prev_auto = sig.get("auto_outcome", "OPEN")
        prev_be = sig.get("be_outcome", "OPEN")
        # When replaying from signal emission, start hit_1r=False so pre-1R pullbacks never trigger BE_HIT.
        init_hit_1r = False if covers_from_entry else (bool(sig.get("alerted_1r", False)) or prev_be == "BE_HIT")
        init_be = "OPEN" if covers_from_entry else prev_be

        if not sub_replay.empty:
            outcome, be_outcome, hit_1r, max_fav_pips, max_adv_pips = _replay_signal_bars(
                sub_replay, entry, sl, tp, direction, risk_dist, be_1r, pip_size,
                initial_hit_1r=init_hit_1r,
                initial_be_outcome=init_be,
                initial_outcome=prev_auto,
                max_fav_pips=max_fav_pips,
                max_adv_pips=max_adv_pips,
                spread_pips=sig_spread_pips,
            )
        else:
            outcome, be_outcome, hit_1r = prev_auto, prev_be, init_hit_1r

        if outcome == "OPEN" and not flat_after.empty:
            flat_bar = flat_after.iloc[0]
            raw_open = float(flat_bar["open"])
            exit_px = raw_open if direction == "BUY" else (raw_open + spread_offset)
            dec = int(sig.get("decimals", 2))
            sig["exit_price"] = round(exit_px, dec)
            outcome = "TIME_EXIT"
            if be_outcome == "OPEN":
                be_outcome = "TIME_EXIT"

        risk_pips = risk_dist / pip_size if risk_dist > 0 else 0.0
        sig["max_profit_pips"] = round(max_fav_pips, 1)
        sig["max_profit_r"] = round(max_fav_pips / risk_pips, 2) if risk_pips > 0 else 0.0
        sig["max_dd_pips"] = round(max_adv_pips, 1)
        sig["max_dd_r"] = round(max_adv_pips / risk_pips, 2) if risk_pips > 0 else 0.0
        sig["auto_outcome"] = outcome
        sig["be_outcome"] = be_outcome
        sig["be_verified_v2"] = True
        if outcome in ("TP_HIT", "SL_HIT", "TIME_EXIT"):
            events.append({"type": outcome, "signal": dict(sig)})
        elif hit_1r and not sig.get("alerted_1r"):
            sig["alerted_1r"] = True
            events.append({"type": "BREAKEVEN_1R", "signal": dict(sig)})

    return events


def get_economic_calendar() -> List[dict]:
    """Fetch current weekly USD High/Medium calendar with cached fallback."""
    history = _load_history()
    return _fetch_economic_news(history.get("news"))


def _make_signal_id(sig: Any, ts_utc_iso: str) -> str:
    sig_num = getattr(sig, "signal_num", None)
    num_part = f"#{sig_num}" if sig_num is not None else ""
    raw = f"{ts_utc_iso[:16]}|{num_part}|{sig.strategy_name}|{sig.direction}|{sig.entry}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _write_output_json(payload: Dict[str, Any]) -> None:
    _atomic_json_write(OUTPUT_JSON_PATH, payload)


def export_dashboard_snapshot(
    price: dict,
    df4h: Optional[pd.DataFrame] = None,
    df1h: Optional[pd.DataFrame] = None,
    df30m: Optional[pd.DataFrame] = None,
    df15m: Optional[pd.DataFrame] = None,
    df5m: Optional[pd.DataFrame] = None,
    htf_bias: str = "NEUTRAL",
    htf_text: str = "",
    reason_1h: str = "",
    emitted_signals: Optional[List[Any]] = None,
    risk_info: Optional[Dict[str, Any]] = None,
    news_items: Optional[List[dict]] = None,
    symbol: str = "XAU/USD",
    price_decimals: int = 2,
    preserve_primary_market: bool = False,
) -> List[dict]:
    """Update persistent dashboard history and write static JSON for GitHub Pages."""
    history = _load_history()
    now_utc = datetime.now(timezone.utc)
    now_tehran = datetime.now(TIMEZONE)

    ts_utc_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    ts_tehran_str = now_tehran.strftime("%Y-%m-%d %H:%M")

    is_gbp_isolated = bool(preserve_primary_market or symbol == "GBP/USD")
    sig_key = "gbpusd_signals" if is_gbp_isolated else "signals"
    signals: List[dict] = history.get(sig_key, [])
    existing_ids = {s.get("id") for s in signals}

    risk = risk_info or {}
    is_fx_sym = symbol in ("EUR/USD", "GBP/USD") or price_decimals >= 4
    live_spread_pips = risk.get("spread") if (is_fx_sym and risk.get("spread") is not None) else price.get("spread_pips")

    for sig in (emitted_signals or []):
        sig_id = _make_signal_id(sig, ts_utc_iso)
        if sig_id in existing_ids:
            continue
        passed_reasons = [
            f"{c.name}: {c.detail}" for c in getattr(sig, "checks", []) if c.passed
        ][:4]
        dec = int(getattr(sig, "decimals", price_decimals))
        sig_sym = getattr(sig, "symbol", symbol)
        entry_rec = {
            "id": sig_id,
            "symbol": sig_sym,
            "decimals": dec,
            "signal_num": int(sig.signal_num) if getattr(sig, "signal_num", None) is not None else None,
            "timestamp_utc": ts_utc_iso,
            "timestamp_tehran": ts_tehran_str,
            "strategy_name": sig.strategy_name,
            "timeframe": sig.timeframe,
            "direction": sig.direction,
            "entry": round(float(sig.entry), dec),
            "stop_loss": round(float(sig.stop_loss), dec),
            "take_profit": round(float(sig.take_profit), dec),
            "rr_ratio": round(float(sig.rr_ratio), 2),
            "win_probability": round(float(sig.win_probability), 1),
            "confluence": int(getattr(sig, "confluence", 0)),
            "total_checks": int(getattr(sig, "total_checks", 0)),
            "reasons": passed_reasons,
            "auto_outcome": "OPEN",
        }
        if sig_sym in ("EUR/USD", "GBP/USD") or dec >= 4:
            entry_rec["commission_pips"] = (
                GBPUSD_COMMISSION_PIPS if sig_sym == "GBP/USD" else EURUSD_COMMISSION_PIPS
            )
            if live_spread_pips is not None:
                entry_rec["spread_pips"] = round(float(live_spread_pips), 2)
        signals.insert(0, entry_rec)
        existing_ids.add(sig_id)

    lifecycle_events = _evaluate_open_signals(signals, df5m, active_symbol=symbol)
    signals = signals[:MAX_SIGNALS_KEEP]

    news = news_items if news_items is not None else _fetch_economic_news(history.get("news"))

    default_source = (
        GBPUSD_SYMBOL
        if symbol == "GBP/USD"
        else (EURUSD_SYMBOL if is_fx_sym else "OANDA:XAUUSD")
    )
    comm_pips = (
        GBPUSD_COMMISSION_PIPS
        if symbol == "GBP/USD"
        else (EURUSD_COMMISSION_PIPS if is_fx_sym else 0.0)
    )
    market_snapshot = {
        "symbol": symbol,
        "decimals": price_decimals,
        "price": price.get("price"),
        "bid": price.get("bid"),
        "ask": price.get("ask"),
        "spread": risk.get("spread"),
        "spread_unit": risk.get("spread_unit", "$"),
        "spread_warning": risk.get("spread_warning", ""),
        "news_warning": risk.get("news_warning", ""),
        "change_24h": price.get("change_24h", 0.0),
        "source": price.get("source", default_source),
        "broker": EURUSD_BROKER_NAME if is_fx_sym else "OANDA",
        "commission_pips": comm_pips,
        "htf_bias": htf_bias,
        "htf_text": htf_text,
        "reason_1h": reason_1h,
        "indicators_4h": _extract_tf_snapshot(df4h, price_decimals),
        "indicators_1h": _extract_tf_snapshot(df1h, price_decimals),
        "indicators_30m": _extract_tf_snapshot(df30m, price_decimals),
        "indicators_15m": _extract_tf_snapshot(df15m, price_decimals),
        "indicators_5m": _extract_tf_snapshot(df5m, price_decimals),
    }

    if is_gbp_isolated:
        history["gbpusd_signals"] = signals
        history["gbpusd_market"] = market_snapshot
    else:
        history["signals"] = signals
        history["market"] = market_snapshot

    history["news"] = news
    history["news_updated_utc"] = ts_utc_iso
    history["updated_at_tehran"] = ts_tehran_str

    payload = {
        "updated_at_utc": ts_utc_iso,
        "updated_at_tehran": ts_tehran_str,
        "market": history.get("market", {}),
        "signals": history.get("signals", []),
        "news": news,
    }
    if history.get("gbpusd_market"):
        payload["gbpusd_market"] = history["gbpusd_market"]
    if history.get("gbpusd_signals"):
        payload["gbpusd_signals"] = history["gbpusd_signals"]

    _attach_indices_to_payload(history, payload)

    _save_history(history)
    _write_output_json(payload)
    logger.info(f"Dashboard snapshot exported ({len(signals)} signals [{sig_key}], {len(news)} news items).")
    return lifecycle_events


def _indices_signature(history: Dict[str, Any]) -> tuple:
    def _sig_snap(items: Optional[List[dict]]) -> tuple:
        return tuple(
            (
                item.get("id", ""),
                item.get("auto_outcome", ""),
                item.get("be_outcome", ""),
                item.get("exit_price"),
            )
            for item in (items or [])
        )

    return (
        _sig_snap(history.get("us30_signals")),
        _sig_snap(history.get("btcusd_signals")),
        _sig_snap(history.get("xauusd_signals")),
        (history.get("us30_market") or {}).get("price"),
        (history.get("btcusd_market") or {}).get("price"),
        (history.get("xauusd_market") or {}).get("price"),
    )


def _merge_signals_by_id(primary: Optional[List[dict]], secondary: Optional[List[dict]], limit: int = MAX_SIGNALS_KEEP) -> List[dict]:
    """Merge two signal lists deduplicated by `id`, keeping primary entries on conflict, newest first."""
    merged: Dict[str, dict] = {}
    for src in (secondary or []):
        if isinstance(src, dict) and src.get("id"):
            merged[str(src["id"])] = src
    for src in (primary or []):
        if isinstance(src, dict) and src.get("id"):
            merged[str(src["id"])] = src
    out = list(merged.values())
    out.sort(key=lambda s: (str(s.get("timestamp_utc") or ""), int(s.get("signal_num") or 0)), reverse=True)
    return out[:limit]


def _attach_indices_to_payload(history: Dict[str, Any], payload: Dict[str, Any]) -> None:
    """Merge live BTCUSD + AI history from trading_bot with any historical US30/BTC records in indices_bot DB."""
    local_btc_sigs = list(history.get("btcusd_signals") or [])
    local_btc_mkt = history.get("btcusd_market") if isinstance(history.get("btcusd_market"), dict) else {}

    if is_mongo_enabled():
        snap = mongo_load_indices_snapshot(symbols=("US30", "BTCUSD"), max_signals=MAX_SIGNALS_KEEP)
        if snap:
            if snap.get("us30_signals"):
                history["us30_signals"] = snap["us30_signals"]
            if snap.get("us30_market"):
                history["us30_market"] = snap["us30_market"]
            if snap.get("btcusd_signals"):
                history["btcusd_signals"] = _merge_signals_by_id(local_btc_sigs, snap["btcusd_signals"])
            elif local_btc_sigs:
                history["btcusd_signals"] = local_btc_sigs
            if local_btc_mkt and local_btc_mkt.get("price"):
                history["btcusd_market"] = local_btc_mkt
            elif snap.get("btcusd_market"):
                history["btcusd_market"] = snap["btcusd_market"]

    for key in ("us30_market", "us30_signals", "btcusd_market", "btcusd_signals", "xauusd_market", "xauusd_signals", "ai_signals", "ai_status"):
        if history.get(key):
            payload[key] = history[key]


def export_xauusd_dashboard_snapshot(
    price: dict,
    df1h: Optional[pd.DataFrame],
    df15m: Optional[pd.DataFrame],
    df5m: Optional[pd.DataFrame],
    xau_signals: List[dict],
    htf_bias: str = "NEUTRAL",
    htf_text: str = "",
    reason: str = "",
    risk_info: Optional[Dict[str, Any]] = None,
) -> None:
    """Persist live XAU/USD market snapshot and PB_LIMIT_EUR25 signals into MongoDB & dashboard JSON."""
    history = _load_history()
    now_utc = datetime.now(timezone.utc)
    now_tehran = datetime.now(TIMEZONE)
    ts_utc_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    ts_tehran_str = now_tehran.strftime("%Y-%m-%d %H:%M")

    risk = risk_info or {}
    spread_val = risk.get("spread")
    if spread_val is None and price.get("ask") is not None and price.get("bid") is not None:
        spread_val = round(abs(float(price["ask"]) - float(price["bid"])), 2)

    normalized_xau = []
    for s in (xau_signals or []):
        if isinstance(s, dict):
            rec = dict(s)
            rec["symbol"] = "XAU/USD"
            normalized_xau.append(rec)

    xau_market = {
        "symbol": "XAU/USD",
        "decimals": 2,
        "price": price.get("price"),
        "bid": price.get("bid"),
        "ask": price.get("ask"),
        "spread": spread_val,
        "spread_unit": "$",
        "spread_warning": risk.get("spread_warning", ""),
        "news_warning": risk.get("news_warning", ""),
        "change_24h": price.get("change_24h", 0.0),
        "source": price.get("source", "OANDA:XAUUSD"),
        "broker": "Trendo ECN",
        "commission_pips": GOLD_PB_COMMISSION_USD,
        "htf_bias": htf_bias,
        "htf_text": htf_text or f"{GOLD_PB_STRATEGY_NAME} (RR 1:2)",
        "reason_1h": reason,
        "indicators_1h": _extract_tf_snapshot(df1h, 2),
        "indicators_15m": _extract_tf_snapshot(df15m, 2),
        "indicators_5m": _extract_tf_snapshot(df5m, 2),
    }

    history["xauusd_market"] = xau_market
    history["xauusd_signals"] = _merge_signals_by_id(normalized_xau, history.get("xauusd_signals"))
    history["updated_at_tehran"] = ts_tehran_str

    payload: Dict[str, Any] = {
        "updated_at_utc": ts_utc_iso,
        "updated_at_tehran": ts_tehran_str,
        "market": history.get("market", {}),
        "signals": history.get("signals", []),
        "news": history.get("news", []),
    }
    if history.get("gbpusd_market"):
        payload["gbpusd_market"] = history["gbpusd_market"]
    if history.get("gbpusd_signals"):
        payload["gbpusd_signals"] = history["gbpusd_signals"]

    _attach_indices_to_payload(history, payload)
    _save_history(history)
    _write_output_json(payload)
    logger.info(f"XAU/USD dashboard snapshot exported ({len(payload.get('xauusd_signals', []))} signals).")


def export_btcusd_dashboard_snapshot(
    price: dict,
    df1h: Optional[pd.DataFrame],
    df5m: Optional[pd.DataFrame],
    btc_signals: List[dict],
    reason: str = "",
    risk_info: Optional[Dict[str, Any]] = None,
) -> None:
    """Persist live BTCUSD market snapshot and BTC sweep signals into MongoDB & dashboard JSON."""
    history = _load_history()
    now_utc = datetime.now(timezone.utc)
    now_tehran = datetime.now(TIMEZONE)
    ts_utc_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    ts_tehran_str = now_tehran.strftime("%Y-%m-%d %H:%M")

    risk = risk_info or {}
    spread_val = risk.get("spread")
    if spread_val is None and price.get("ask") is not None and price.get("bid") is not None:
        spread_val = round(abs(float(price["ask"]) - float(price["bid"])), 2)

    normalized_btc = []
    for s in (btc_signals or []):
        if isinstance(s, dict):
            rec = dict(s)
            if rec.get("symbol") == "BTC/USD":
                rec["symbol"] = "BTCUSD"
            normalized_btc.append(rec)

    btc_market = {
        "symbol": "BTCUSD",
        "decimals": 2,
        "price": price.get("price"),
        "bid": price.get("bid"),
        "ask": price.get("ask"),
        "spread": spread_val,
        "spread_unit": "$",
        "spread_warning": risk.get("spread_warning", ""),
        "news_warning": risk.get("news_warning", ""),
        "change_24h": price.get("change_24h", 0.0),
        "source": price.get("source", "BINANCE:BTCUSDT"),
        "broker": "Trendo ECN",
        "commission_pips": 10.0,
        "htf_bias": "NEUTRAL",
        "htf_text": "BTCUSD 1H Liquidity Sweep (RR 1:3)",
        "reason_1h": reason,
        "indicators_1h": _extract_tf_snapshot(df1h, 2),
        "indicators_5m": _extract_tf_snapshot(df5m, 2),
    }

    history["btcusd_market"] = btc_market
    history["btcusd_signals"] = _merge_signals_by_id(normalized_btc, history.get("btcusd_signals"))
    history["updated_at_tehran"] = ts_tehran_str

    payload: Dict[str, Any] = {
        "updated_at_utc": ts_utc_iso,
        "updated_at_tehran": ts_tehran_str,
        "market": history.get("market", {}),
        "signals": history.get("signals", []),
        "news": history.get("news", []),
    }
    if history.get("gbpusd_market"):
        payload["gbpusd_market"] = history["gbpusd_market"]
    if history.get("gbpusd_signals"):
        payload["gbpusd_signals"] = history["gbpusd_signals"]

    _attach_indices_to_payload(history, payload)
    _save_history(history)
    _write_output_json(payload)
    logger.info(f"BTCUSD dashboard snapshot exported ({len(payload.get('btcusd_signals', []))} signals).")


def _news_signature(items: Optional[List[dict]]) -> List[tuple]:
    return [
        (
            item.get("title", ""),
            item.get("date_utc", ""),
            item.get("actual", ""),
            bool(item.get("is_today", False)),
        )
        for item in (items or [])
    ]


def refresh_dashboard_from_cache(price: Optional[dict] = None) -> bool:
    """
    Lightweight refresh when outside active scan hours (e.g. weekends/night).
    Returns True if meaningful data (price, news items, or initial file) changed.
    """
    history = _load_history()
    now_utc = datetime.now(timezone.utc)
    now_tehran = datetime.now(TIMEZONE)
    ts_utc_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    ts_tehran_str = now_tehran.strftime("%Y-%m-%d %H:%M")

    prev_news = history.get("news", [])
    prev_indices_sig = _indices_signature(history)
    news = _fetch_economic_news(prev_news)
    market = history.get("market", {})
    has_price_update = bool(price and price.get("price"))
    if has_price_update:
        market = {**market, **price}

    payload = {
        "updated_at_utc": ts_utc_iso,
        "updated_at_tehran": ts_tehran_str,
        "market": market,
        "signals": history.get("signals", []),
        "news": news,
    }
    if history.get("gbpusd_market"):
        payload["gbpusd_market"] = history["gbpusd_market"]
    if history.get("gbpusd_signals"):
        payload["gbpusd_signals"] = history["gbpusd_signals"]

    _attach_indices_to_payload(history, payload)

    meaningful_change = (
        has_price_update
        or not OUTPUT_JSON_PATH.exists()
        or _news_signature(news) != _news_signature(prev_news)
        or _indices_signature(history) != prev_indices_sig
    )
    history["news"] = news
    history["news_updated_utc"] = ts_utc_iso
    history["updated_at_tehran"] = ts_tehran_str
    history["market"] = market
    _save_history(history)
    _write_output_json(payload)
    return meaningful_change
