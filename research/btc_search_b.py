"""
BTC strategy search round B: raise sweep frequency toward user's gate
(>=10 trades/month AND >=$15/month at 0.01 lot, Trendo costs).

Round A star: BTC1H_SWEEP_RR3 — PF 1.41/1.43/1.38 (FULL/IS/OOS @$5) but only
5.5/mo and $6.5/mo @0.01. Round B variants:
  BTC30_SWEEP_RR3 / RR2 / MID : sweep logic on 30M (48-bar = 24h lookback)
  BTC15_SWEEP_RR3             : sweep on 15M (96-bar = 24h lookback)
  BTC1H_SWEEP_RR3_NOVOL       : 1H sweep without volume filter (more trades)
  BTC1H_SWEEP_RR4             : same 1H signals, RR 4
  BTC1H_SWEEP_RR3_HOLD3D      : 1H sweep RR3 held up to 3 days (swap -$25/lot/night
                                deducted per night held; flat 21:00 UTC day+3)

Same simulation otherwise: commission $10/lot, spread $5/$10/$20, SL-first,
next-5m-open fill. ALL results reported.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from baseline_backtest import load_m5  # noqa: E402
from btc_search import COMMISSION_USD, SPREAD_SCENARIOS, _prep, period_report  # noqa: E402
from strategies.backtester import resample_ohlcv  # noqa: E402


def _sweep(ev, i, lookback, use_vol=True, rr_mode=3.0):
    if i < lookback + 2:
        return None
    r = ev.iloc[i]
    cols = ("atr", "adx", "rsi", "vol_sma20")
    if any(pd.isna(r[c]) for c in cols):
        return None
    if float(r["adx"]) > 35 or float(r["atr"]) / float(r["close"]) < 0.0015:
        return None
    if use_vol and (float(r["vol_sma20"]) <= 0 or float(r["volume"]) < 1.10 * float(r["vol_sma20"])):
        return None
    prev = ev.iloc[i - lookback:i]
    prev_hi, prev_lo = float(prev["high"].max()), float(prev["low"].min())
    close, open_ = float(r["close"]), float(r["open"])
    sl_dist = max(10.0, 1.2 * float(r["atr"]))
    mid = (prev_hi + prev_lo) / 2
    if float(r["high"]) > prev_hi and close < prev_hi and close < open_ and float(r["rsi"]) > 55:
        if rr_mode == "mid":
            if (close - mid) < 1.5 * sl_dist:
                return None
            return "SELL", sl_dist, mid
        return "SELL", sl_dist, close - rr_mode * sl_dist
    if float(r["low"]) < prev_lo and close > prev_lo and close > open_ and float(r["rsi"]) < 45:
        if rr_mode == "mid":
            if (mid - close) < 1.5 * sl_dist:
                return None
            return "BUY", sl_dist, mid
        return "BUY", sl_dist, close + rr_mode * sl_dist
    return None


def _simulate(direction, fill_raw, sl, tp, spread, future, deadline):
    entry_fill = fill_raw + spread if direction == "BUY" else fill_raw
    for ts, bar in future.iterrows():
        if ts >= deadline:
            exit_px = float(bar["open"]) if direction == "BUY" else float(bar["open"]) + spread
            return ts, exit_px, "FLAT"
        hi, lo = float(bar["high"]), float(bar["low"])
        if direction == "BUY":
            if lo <= sl:
                return ts, sl, "SL"
            if hi >= tp:
                return ts, tp, "TP"
        else:
            if hi + spread >= sl:
                return ts, sl, "SL"
            if lo + spread <= tp:
                return ts, tp, "TP"
    last_ts = future.index[-1]
    last_close = float(future.iloc[-1]["close"])
    return last_ts, (last_close if direction == "BUY" else last_close + spread), "OPEN_END"


def run_candidate(name, ev, df5_raw, fn, delta, win_start, win_end, hold_days=0, swap_per_night=0.0, cooldown_min=60):
    idx5 = df5_raw.index
    trades: list[dict] = []
    busy_until = None
    last_by_dir: dict = {}
    warmup = 260
    for pos in range(warmup, len(ev)):
        bar_ts = ev.index[pos]
        t_eval = bar_ts + delta
        if t_eval.weekday() >= 5 or not (win_start <= t_eval.hour < win_end):
            continue
        if busy_until is not None and t_eval <= busy_until:
            continue
        res = fn(ev, pos)
        if res is None:
            continue
        direction, sl_dist, tp_price = res
        last = last_by_dir.get(direction)
        if last is not None and (t_eval - last) < pd.Timedelta(minutes=cooldown_min):
            continue
        close_px = float(ev.iloc[pos]["close"])
        sl_price = close_px - sl_dist if direction == "BUY" else close_px + sl_dist
        if direction == "BUY" and tp_price <= close_px:
            continue
        if direction == "SELL" and tp_price >= close_px:
            continue
        fill_pos = int(np.searchsorted(idx5.values, np.datetime64(t_eval)))
        if fill_pos >= len(idx5):
            break
        fill_raw = float(df5_raw.iloc[fill_pos]["open"])
        deadline_day = t_eval.normalize() + pd.Timedelta(days=hold_days)
        deadline = deadline_day.replace(hour=21)
        end_pos = min(len(idx5), int(np.searchsorted(idx5.values, np.datetime64(deadline))) + 1)
        future = df5_raw.iloc[fill_pos:end_pos]
        if future.empty:
            continue
        last_by_dir[direction] = t_eval
        busy_until = None
        for spread in SPREAD_SCENARIOS:
            entry_fill = fill_raw + spread if direction == "BUY" else fill_raw
            risk = abs(entry_fill - sl_price)
            if risk <= 0:
                continue
            exit_ts, exit_px, outcome = _simulate(direction, fill_raw, sl_price, tp_price, spread, future, deadline)
            gross = (exit_px - entry_fill) if direction == "BUY" else (entry_fill - exit_px)
            nights = max(0, (pd.Timestamp(exit_ts).date() - pd.Timestamp(t_eval).date()).days)
            net = gross - COMMISSION_USD - swap_per_night * nights
            trades.append({
                "candidate": name, "spread_usd": spread,
                "entry_time": str(t_eval), "exit_time": str(exit_ts),
                "direction": direction, "outcome": outcome,
                "net_usd_points": round(net, 2),
                "pnl_r": round(net / risk, 4),
                "risk_usd": round(risk, 2),
                "rr": round(abs(tp_price - close_px) / sl_dist, 2) if sl_dist else 0,
            })
            if spread == SPREAD_SCENARIOS[0]:
                busy_until = exit_ts
    return trades, ev.index[warmup] + delta, ev.index[-1] + delta


def main() -> None:
    ap = argparse.ArgumentParser(description="BTC strategy search round B")
    ap.add_argument("--btc-m5", default=str(REPO_ROOT / "mt5_data" / "BTCUSD_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    args = ap.parse_args()

    raw5 = load_m5(Path(args.btc_m5))
    f1h = _prep(resample_ohlcv(raw5, "1h"))
    f30 = _prep(resample_ohlcv(raw5, "30min"))
    f15 = _prep(resample_ohlcv(raw5, "15min"))

    specs = [
        ("BTC30_SWEEP_RR3", f30, lambda ev, i: _sweep(ev, i, 48, True, 3.0), pd.Timedelta(minutes=30), 6, 21, 0, 0.0),
        ("BTC30_SWEEP_RR2", f30, lambda ev, i: _sweep(ev, i, 48, True, 2.0), pd.Timedelta(minutes=30), 6, 21, 0, 0.0),
        ("BTC30_SWEEP_MID", f30, lambda ev, i: _sweep(ev, i, 48, True, "mid"), pd.Timedelta(minutes=30), 6, 21, 0, 0.0),
        ("BTC15_SWEEP_RR3", f15, lambda ev, i: _sweep(ev, i, 96, True, 3.0), pd.Timedelta(minutes=15), 6, 21, 0, 0.0),
        ("BTC1H_SWEEP_RR3_NOVOL", f1h, lambda ev, i: _sweep(ev, i, 48, False, 3.0), pd.Timedelta(hours=1), 7, 21, 0, 0.0),
        ("BTC1H_SWEEP_RR4", f1h, lambda ev, i: _sweep(ev, i, 48, True, 4.0), pd.Timedelta(hours=1), 7, 21, 0, 0.0),
        ("BTC1H_SWEEP_RR3_HOLD3D", f1h, lambda ev, i: _sweep(ev, i, 48, True, 3.0), pd.Timedelta(hours=1), 7, 21, 3, 25.0),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# BTC Strategy Search — Round B (Trendo-Simulated)",
        "",
        "Frequency variants of the Round-A sweep winner. Same costs; HOLD3D deducts $25/lot/night swap.",
        "Gate (user): >=10 trades/month AND >=$15/month net at 0.01 lot (FULL), OOS profitable at $10 spread.",
        "",
        "| Candidate | Spread$ | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | $/mo@0.01 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, ev, fn, delta, ws, we, hold, swap in specs:
        trades, span_start, span_end = run_candidate(name, ev, raw5, fn, delta, ws, we, hold_days=hold, swap_per_night=swap)
        all_trades.extend(trades)
        report["candidates"][name] = {}
        for spread in SPREAD_SCENARIOS:
            subset = [t for t in trades if t["spread_usd"] == spread]
            rep = period_report(subset, span_start, span_end)
            report["candidates"][name][str(spread)] = rep
            for period in ("FULL", "IS", "OOS"):
                s = rep[period]
                pf = s["profit_factor"] if s["profit_factor"] is not None else "inf"
                lines.append(
                    f"| {name} | {spread} | {period} | {s['trades']} | {s['trades_per_month']} | {s['win_rate_pct']} | "
                    f"{s['net_r']:+.2f} | {s['expectancy_r']:+.3f} | {pf} | {s['max_drawdown_r']} | {s['net_usd_0.01_lot_per_month']:+.2f} |"
                )
        print(f"{name}: done ({len([t for t in trades if t['spread_usd']==5.0])} base trades)")
    lines.append("")
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "btc_search_b.json").write_text(json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8")
    (outdir / "btc_search_b.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
