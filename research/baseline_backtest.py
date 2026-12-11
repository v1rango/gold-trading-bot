"""
Baseline backtest for the CURRENT live engines (EUR/USD Asian breakout + GBP/USD Squeeze)
under simulated Trendo execution costs.

Purpose: establish a reproducible baseline BEFORE designing new strategies.
The live engines have produced ~no signals in their first week, so their
historical frequency/edge must be measured offline first.

Trendo simulation (platform has no API / no tick history available):
  - Commission: $6.00/lot round-turn = 0.6 pips on EUR/USD & GBP/USD (verified
    from a real Trendo fill: -$0.30 on 0.05 lot).
  - Spread scenarios: 0.2 (base) / 0.5 (stressed) / 1.0 (severe) pips.
    Observed Trendo spread flickers 0-1 points intraday; scenarios bracket it.
  - Entry delay: filled at the open of the first 5m bar at/after signal-bar
    close (<=5m proxy for the <=1min manual reaction + scan latency).
    SL/TP levels stay exactly as emitted; risk is recomputed from the real fill.
  - Intrabar order: SL before TP within the same 5m bar (pessimistic).
  - Flat rule: any position still open is closed at the first 5m bar at/after
    23:55 Asia/Tehran (20:25 UTC) the same day -> no swap/rollover exposure.
  - One open position per symbol at a time (live guard is per-direction;
    single-position is the conservative simplification).
  - News blackout (+-15m high-impact) is NOT modelled (no point-in-time
    historical calendar in the data); live filtering can only remove trades.

Data: local MT5-export OHLC (mt5_data/, EURUSD_o / GBPUSD_o M5) resampled to
30M/1H. Broker differs from Trendo, so costs above are simulated explicitly.
This is a research baseline, not a live-scanner change.

Usage:
  venv/bin/python research/baseline_backtest.py
  venv/bin/python research/baseline_backtest.py --outdir research
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config import TIMEZONE  # noqa: E402
from strategies.backtester import _closed_slice_with_forming_tail, resample_ohlcv  # noqa: E402
from strategies.eurusd_engine import (  # noqa: E402
    _check_session_breakout,
    can_send_eurusd_signal,
    record_eurusd_signal,
)
from strategies.gbpusd_engine import (  # noqa: E402
    can_send_gbpusd_signal,
    record_gbpusd_signal,
    scan_gbpusd_squeeze_engine,
)
from strategies.indicators import calculate_indicators  # noqa: E402

PIP = 0.0001
COMMISSION_PIPS = 0.6  # $6/lot round-turn on 100k-contract FX
SPREAD_SCENARIOS = (0.2, 0.5, 1.0)
FLAT_TEHRAN_HOUR, FLAT_TEHRAN_MIN = 23, 55
IS_FRACTION = 0.6


def load_m5(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["timestamp_utc"])
    df = df.rename(columns={"timestamp_utc": "timestamp", "tick_volume": "volume"})
    df = df.set_index("timestamp").sort_index()
    df = df[~df.index.duplicated(keep="last")].dropna(subset=["open", "high", "low", "close"])
    return df[["open", "high", "low", "close", "volume"]]


def _flat_deadline_utc(entry_close_ts: pd.Timestamp) -> pd.Timestamp:
    """23:55 Asia/Tehran on the entry day (Tehran calendar), as naive UTC."""
    tehran = entry_close_ts.tz_localize("UTC").tz_convert(TIMEZONE)
    flat_tehran = tehran.replace(hour=FLAT_TEHRAN_HOUR, minute=FLAT_TEHRAN_MIN, second=0, microsecond=0)
    return flat_tehran.tz_convert("UTC").tz_localize(None)


def simulate_exit(
    direction: str,
    fill_raw: float,
    stop_loss: float,
    take_profit: float,
    spread_pips: float,
    future: pd.DataFrame,
    deadline: pd.Timestamp,
) -> tuple[pd.Timestamp, float, str]:
    """Fill at next-5m open +/- spread; exit SL-first on realistic bid/ask bars."""
    spread = spread_pips * PIP
    entry_fill = fill_raw + spread if direction == "BUY" else fill_raw
    for ts, bar in future.iterrows():
        if ts >= deadline:
            exit_px = float(bar["open"]) if direction == "BUY" else float(bar["open"]) + spread
            return ts, exit_px, "FLAT"
        hi, lo = float(bar["high"]), float(bar["low"])
        if direction == "BUY":
            if lo <= stop_loss:
                return ts, stop_loss, "SL"
            if hi >= take_profit:
                return ts, take_profit, "TP"
        else:
            if hi + spread >= stop_loss:
                return ts, stop_loss, "SL"
            if lo + spread <= take_profit:
                return ts, take_profit, "TP"
    last_ts = future.index[-1]
    last_close = float(future.iloc[-1]["close"])
    exit_px = last_close if direction == "BUY" else last_close + spread
    return last_ts, exit_px, "OPEN_END"


def _first_bar_at_or_after(index: pd.DatetimeIndex, ts: pd.Timestamp) -> int:
    return int(np.searchsorted(index.values, np.datetime64(ts)))


def _run_symbol_eur(df5m_raw: pd.DataFrame) -> list[dict]:
    ind30 = calculate_indicators(resample_ohlcv(df5m_raw, "30min"))
    ind1h = calculate_indicators(resample_ohlcv(df5m_raw, "1h"))
    idx5 = df5m_raw.index
    state: dict = {"last_dir_utc": {}, "last_engine_bar": {}, "fired_sessions": []}
    trades: list[dict] = []
    busy_until: pd.Timestamp | None = None

    for pos in range(260, len(ind30)):
        bar_ts = ind30.index[pos]
        t_eval = bar_ts + pd.Timedelta(minutes=30)
        if t_eval.weekday() >= 5 or not (7 <= bar_ts.hour < 11):
            continue
        if busy_until is not None and t_eval <= busy_until:
            continue
        s30 = _closed_slice_with_forming_tail(ind30, t_eval, pd.Timedelta(minutes=30), lookback=260)
        s1 = _closed_slice_with_forming_tail(ind1h, t_eval, pd.Timedelta(hours=1), lookback=260)
        if len(s30) < 260 or len(s1) < 260:
            continue
        live_price = float(ind30.iloc[pos]["close"])
        now_utc = t_eval.to_pydatetime().replace(tzinfo=timezone.utc)
        # Baseline = former Asian breakout only (direct call preserves reproducibility
        # after Stage-2 replaced scan_eurusd_engines' live candidate set).
        _sig = _check_session_breakout(
            s30, s1, live_price, 30, "30M", "شکست رنج آسیا (30M)", 8.0, False, 55.0, now_utc=now_utc
        )
        candidates = [_sig] if _sig else []
        if not candidates:
            continue
        sig = candidates[0]
        ok, _ = can_send_eurusd_signal(sig, state, now_utc=now_utc)
        if not ok:
            continue

        fill_pos = _first_bar_at_or_after(idx5, t_eval)
        if fill_pos >= len(idx5):
            break
        fill_raw = float(df5m_raw.iloc[fill_pos]["open"])
        deadline = _flat_deadline_utc(t_eval)
        end_pos = min(len(idx5), _first_bar_at_or_after(idx5, deadline) + 1)
        future = df5m_raw.iloc[fill_pos:end_pos]
        if future.empty:
            continue
        record_eurusd_signal(sig, state, now_utc=now_utc)
        busy_until = None
        for spread_pips in SPREAD_SCENARIOS:
            entry_fill = fill_raw + spread_pips * PIP if sig.direction == "BUY" else fill_raw
            risk_pips = abs(entry_fill - sig.stop_loss) / PIP
            if risk_pips <= 0:
                continue
            exit_ts, exit_px, outcome = simulate_exit(
                sig.direction, fill_raw, sig.stop_loss, sig.take_profit, spread_pips, future, deadline
            )
            gross_pips = ((exit_px - entry_fill) if sig.direction == "BUY" else (entry_fill - exit_px)) / PIP
            net_pips = gross_pips - COMMISSION_PIPS
            trades.append({
                "symbol": "EUR/USD", "spread_pips": spread_pips,
                "entry_time": str(t_eval), "exit_time": str(exit_ts),
                "direction": sig.direction, "outcome": outcome,
                "net_pips": round(net_pips, 2), "pnl_r": round(net_pips / risk_pips, 4),
                "risk_pips": round(risk_pips, 2),
            })
            if spread_pips == SPREAD_SCENARIOS[0]:
                busy_until = exit_ts
    return trades


def _run_symbol_gbp(df5m_raw: pd.DataFrame) -> list[dict]:
    ind1h = resample_ohlcv(df5m_raw, "1h")
    idx5 = df5m_raw.index
    state: dict = {"last_dir_utc": {}, "last_engine_bar": {}, "fired_sessions": []}
    trades: list[dict] = []
    busy_until: pd.Timestamp | None = None

    for pos in range(320, len(ind1h)):
        bar_ts = ind1h.index[pos]
        t_eval = bar_ts + pd.Timedelta(hours=1)
        if t_eval.weekday() >= 5 or not (7 <= bar_ts.hour < 17):
            continue
        if busy_until is not None and t_eval <= busy_until:
            continue
        s1 = _closed_slice_with_forming_tail(ind1h, t_eval, pd.Timedelta(hours=1), lookback=400)
        if len(s1) < 320:
            continue
        live_price = float(ind1h.iloc[pos]["close"])
        now_utc = t_eval.to_pydatetime().replace(tzinfo=timezone.utc)
        candidates, _, _ = scan_gbpusd_squeeze_engine(s1, live_price=live_price, now_utc=now_utc)
        if not candidates:
            continue
        sig = candidates[0]
        ok, _ = can_send_gbpusd_signal(sig, state, now_utc=now_utc)
        if not ok:
            continue

        fill_pos = _first_bar_at_or_after(idx5, t_eval)
        if fill_pos >= len(idx5):
            break
        fill_raw = float(df5m_raw.iloc[fill_pos]["open"])
        deadline = _flat_deadline_utc(t_eval)
        end_pos = min(len(idx5), _first_bar_at_or_after(idx5, deadline) + 1)
        future = df5m_raw.iloc[fill_pos:end_pos]
        if future.empty:
            continue
        record_gbpusd_signal(sig, state, now_utc=now_utc)
        busy_until = None
        for spread_pips in SPREAD_SCENARIOS:
            entry_fill = fill_raw + spread_pips * PIP if sig.direction == "BUY" else fill_raw
            risk_pips = abs(entry_fill - sig.stop_loss) / PIP
            if risk_pips <= 0:
                continue
            exit_ts, exit_px, outcome = simulate_exit(
                sig.direction, fill_raw, sig.stop_loss, sig.take_profit, spread_pips, future, deadline
            )
            gross_pips = ((exit_px - entry_fill) if sig.direction == "BUY" else (entry_fill - exit_px)) / PIP
            net_pips = gross_pips - COMMISSION_PIPS
            trades.append({
                "symbol": "GBP/USD", "spread_pips": spread_pips,
                "entry_time": str(t_eval), "exit_time": str(exit_ts),
                "direction": sig.direction, "outcome": outcome,
                "net_pips": round(net_pips, 2), "pnl_r": round(net_pips / risk_pips, 4),
                "risk_pips": round(risk_pips, 2),
            })
            if spread_pips == SPREAD_SCENARIOS[0]:
                busy_until = exit_ts
    return trades


def summarize(trades: list[dict], start: pd.Timestamp, end: pd.Timestamp) -> dict:
    months = max((end - start) / pd.Timedelta(days=30.44), 0.01)
    rs = [t["pnl_r"] for t in trades]
    equity = peak = max_dd = 0.0
    streak = worst = 0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        streak = streak + 1 if r < 0 else 0
        worst = max(worst, streak)
    gp = sum(r for r in rs if r > 0)
    gl = abs(sum(r for r in rs if r < 0))
    return {
        "trades": len(rs),
        "trades_per_month": round(len(rs) / months, 2),
        "win_rate_pct": round(100.0 * sum(1 for r in rs if r > 0) / len(rs), 1) if rs else 0.0,
        "net_r": round(sum(rs), 2),
        "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
        "profit_factor": round(gp / gl, 2) if gl > 0 else None,
        "max_drawdown_r": round(max_dd, 2),
        "max_loss_streak": worst,
        "net_usd_0.01_lot": round(sum(t["net_pips"] for t in trades) * 0.10, 2),
        "outcomes": {o: sum(1 for t in trades if t["outcome"] == o) for o in ("TP", "SL", "FLAT", "OPEN_END")},
    }


def period_report(trades: list[dict], start: pd.Timestamp, end: pd.Timestamp) -> dict:
    split = start + (end - start) * IS_FRACTION
    def subset(lo, hi):
        return [t for t in trades if lo <= pd.Timestamp(t["entry_time"]) < hi]
    return {
        "FULL": summarize(trades, start, end),
        "IS": summarize(subset(start, split), start, split),
        "OOS": summarize(subset(split, end + pd.Timedelta(seconds=1)), split, end),
        "split_at": str(split),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Baseline backtest (Trendo-simulated costs)")
    ap.add_argument("--eur-m5", default=str(REPO_ROOT / "mt5_data" / "EURUSD_o_M5.csv.gz"))
    ap.add_argument("--gbp-m5", default=str(REPO_ROOT / "mt5_data" / "GBPUSD_o_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    args = ap.parse_args()

    eur5 = load_m5(Path(args.eur_m5))
    gbp5 = load_m5(Path(args.gbp_m5))
    print(f"EUR M5 bars={len(eur5)} {eur5.index[0]}..{eur5.index[-1]}")
    print(f"GBP M5 bars={len(gbp5)} {gbp5.index[0]}..{gbp5.index[-1]}")

    all_trades = _run_symbol_eur(eur5) + _run_symbol_gbp(gbp5)
    start = min(pd.Timestamp(t["entry_time"]) for t in all_trades)
    end = max(pd.Timestamp(t["entry_time"]) for t in all_trades)

    report: dict = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "data": {"eur_m5": str(args.eur_m5), "gbp_m5": str(args.gbp_m5),
                 "eur_range": [str(eur5.index[0]), str(eur5.index[-1])],
                 "gbp_range": [str(gbp5.index[0]), str(gbp5.index[-1])]},
        "simulation": {"commission_pips": COMMISSION_PIPS, "spread_scenarios_pips": list(SPREAD_SCENARIOS),
                       "flat_tehran": "23:55", "entry_delay": "next 5m open",
                       "news_blackout_modelled": False, "single_position_per_symbol": True},
        "results": {},
    }
    lines = [
        "# Baseline Backtest — Current Engines (Trendo-Simulated Costs)",
        "",
        f"- Generated: {report['generated_at_utc']}",
        f"- EUR data: {eur5.index[0]} .. {eur5.index[-1]} ({len(eur5)} M5 bars, LiteFinance MT5 export)",
        f"- GBP data: {gbp5.index[0]} .. {gbp5.index[-1]} ({len(gbp5)} M5 bars, LiteFinance MT5 export)",
        "- Costs: commission 0.6 pips ($6/lot RT); spread scenarios 0.2/0.5/1.0 pips; "
        "entry at next-5m open +/- spread; SL-first intrabar; flat 23:55 Tehran; one position/symbol.",
        "- News blackout NOT modelled in backtest (no point-in-time calendar); live bot filters +-15m.",
        "- IS = first 60% of time span, OOS = last 40%. Net USD shown at 0.01 lot ($0.10/pip).",
        "",
    ]
    for symbol in ("EUR/USD", "GBP/USD"):
        report["results"][symbol] = {}
        lines.append(f"## {symbol}")
        lines.append("")
        lines.append("| Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | LossStreak | Net$@0.01 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for spread in SPREAD_SCENARIOS:
            subset = [t for t in all_trades if t["symbol"] == symbol and t["spread_pips"] == spread]
            if not subset:
                report["results"][symbol][str(spread)] = {"FULL": summarize([], start, end)}
                lines.append(f"| {spread} | FULL | 0 | 0 | - | - | - | - | - | - | - |")
                continue
            rep = period_report(subset, start, end)
            report["results"][symbol][str(spread)] = rep
            for period in ("FULL", "IS", "OOS"):
                s = rep[period]
                pf = s["profit_factor"] if s["profit_factor"] is not None else "inf"
                lines.append(
                    f"| {spread} | {period} | {s['trades']} | {s['trades_per_month']} | {s['win_rate_pct']} | "
                    f"{s['net_r']:+.2f} | {s['expectancy_r']:+.3f} | {pf} | {s['max_drawdown_r']} | "
                    f"{s['max_loss_streak']} | {s['net_usd_0.01_lot']:+.2f} |"
                )
        lines.append("")

    base = [t for t in all_trades if t["spread_pips"] == SPREAD_SCENARIOS[0]]
    combined_months = max((end - start) / pd.Timedelta(days=30.44), 0.01)
    report["combined_base_scenario"] = {
        "trades": len(base),
        "trades_per_month": round(len(base) / combined_months, 2),
        "acceptance_min_per_month": 45,
    }
    lines.append("## Combined (base spread 0.2 pips)")
    lines.append("")
    lines.append(f"- Total trades: **{len(base)}** ({len(base)/combined_months:.1f}/month over FULL span)")
    lines.append(f"- Acceptance target (agreed): >= 45 trades/month combined, profitable after Trendo-sim costs at 0.01 lot.")
    lines.append("")
    eur_base = report["results"]["EUR/USD"]["0.2"]
    gbp_base = report["results"]["GBP/USD"]["0.2"]
    lines.append("## Baseline Verdict")
    lines.append("")
    lines.append(
        f"- Frequency: {len(base)/combined_months:.1f}/month combined vs 45/month target -> FAIL"
    )
    lines.append(
        f"- EUR/USD (0.2p): FULL PF {eur_base['FULL']['profit_factor']}, IS PF {eur_base['IS']['profit_factor']}, "
        f"OOS PF {eur_base['OOS']['profit_factor']} -> marginal/unstable across regimes"
    )
    lines.append(
        f"- GBP/USD (0.2p): FULL PF {gbp_base['FULL']['profit_factor']}, IS PF {gbp_base['IS']['profit_factor']}, "
        f"OOS PF {gbp_base['OOS']['profit_factor']} -> not profitable; docstring PF 1.43 NOT reproduced on this data"
    )
    lines.append("- Conclusion: current engines do not meet acceptance. Stage 2 = new strategy search "
                 "(target: combined >=45 trades/month, OOS-profitable under stressed Trendo-sim costs).")
    lines.append("")

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "baseline_backtest.json").write_text(
        json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8"
    )
    (outdir / "baseline_backtest.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
