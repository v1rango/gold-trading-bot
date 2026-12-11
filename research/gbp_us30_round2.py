"""
GBP + US30 search round 2: loosened sweep (frequency) + Donchian/PDBO RR variants.
Same costs/protocol/gates as round 1 (gbp_us30_search.py). ALL reported.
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
from btc_search import _prep  # noqa: E402
from gbp_us30_search import (  # noqa: E402
    PIP,
    _flat_gbp,
    _flat_us30,
    _gbp_pd_breakout,
    _gbp_sweep,
    _sess_gbp,
    _sess_us30,
    _us30_donchian,
    _us30_sweep,
    period_report,
    run_search,
)
from strategies.backtester import resample_ohlcv  # noqa: E402


def _with_rr(res_fn, rr):
    def fn(ev, i, h1, j, ts):
        res = res_fn(ev, i, h1, j, ts) if res_fn.__code__.co_argcount >= 5 else res_fn(ev, i, h1, j)
        if res is None:
            return None
        direction, sl_dist, _tp, sess = res
        close = float(ev.iloc[i]["close"])
        tp = close + rr * sl_dist if direction == "BUY" else close - rr * sl_dist
        return direction, sl_dist, tp, sess
    return fn


def _gbp_sweep_loose(ev, i, h1, j, ts):
    """30M sweep, 24-bar (12h) lookback, no volume filter, ADX<=45, RR3."""
    if i < 26:
        return None
    r = ev.iloc[i]
    if any(pd.isna(r[c]) for c in ("atr", "adx", "rsi")):
        return None
    if float(r["adx"]) > 45:
        return None
    prev = ev.iloc[i - 24:i]
    prev_hi, prev_lo = float(prev["high"].max()), float(prev["low"].min())
    close, open_ = float(r["close"]), float(r["open"])
    sl_dist = max(8 * PIP, 1.2 * float(r["atr"]))
    if float(r["high"]) > prev_hi and close < prev_hi and close < open_ and float(r["rsi"]) > 55:
        return "SELL", sl_dist, close - 3.0 * sl_dist, None
    if float(r["low"]) < prev_lo and close > prev_lo and close > open_ and float(r["rsi"]) < 45:
        return "BUY", sl_dist, close + 3.0 * sl_dist, None
    return None


def _donchian_n(ev, i, h1, j, ts, n=55, rr=2.0):
    if i < n + 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx")) or float(r["adx"]) < 22:
        return None
    win = ev.iloc[i - n:i]
    rh, rl = float(win["high"].max()), float(win["low"].min())
    sl_dist = max(10.0, 1.5 * float(r["atr"]))
    if float(p["close"]) <= rh and float(r["close"]) > rh and float(r["close"]) > float(r["open"]):
        return "BUY", sl_dist, float(r["close"]) + rr * sl_dist, None
    if float(p["close"]) >= rl and float(r["close"]) < rl and float(r["close"]) < float(r["open"]):
        return "SELL", sl_dist, float(r["close"]) - rr * sl_dist, None
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="GBP + US30 search round 2")
    ap.add_argument("--gbp-m5", default=str(REPO_ROOT / "mt5_data" / "GBPUSD_o_M5.csv.gz"))
    ap.add_argument("--ym-m5", default=str(REPO_ROOT / "mt5_data" / "YM_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    args = ap.parse_args()

    gbp5 = load_m5(Path(args.gbp_m5))
    ym5 = load_m5(Path(args.ym_m5))
    g_h1 = _prep(resample_ohlcv(gbp5, "1h"))
    g_30 = _prep(resample_ohlcv(gbp5, "30min"))
    u_h1 = _prep(resample_ohlcv(ym5, "1h"))
    u_30 = _prep(resample_ohlcv(ym5, "30min"))

    specs = [
        ("GBP30_SWEEP_RR3_LOOSE", "GBP", g_30, g_h1, gbp5, _gbp_sweep_loose,
         pd.Timedelta(minutes=30), _sess_gbp(6, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0)),
        ("GBP30_PDBO_RR3", "GBP", g_30, g_h1, gbp5, _with_rr(_gbp_pd_breakout, 3.0),
         pd.Timedelta(minutes=30), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0)),
        ("GBP1H_SWEEP_RR2", "GBP", g_h1, g_h1, gbp5,
         lambda ev, i, h, j, ts: _gbp_sweep(ev, i, h, j, ts, 48, True, 2.0, 10.0),
         pd.Timedelta(hours=1), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0)),
        ("US30_DONCH_RR3", "US30", u_h1, u_h1, ym5, lambda ev, i, h, j, ts: _with_rr(_us30_donchian, 3.0)(ev, i, h, j, ts),
         pd.Timedelta(hours=1), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0)),
        ("US30_DONCH55_RR2", "US30", u_h1, u_h1, ym5, lambda ev, i, h, j, ts: _donchian_n(ev, i, h, j, ts, 55, 2.0),
         pd.Timedelta(hours=1), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0)),
        ("US30_30M_DONCH_RR2", "US30", u_30, u_h1, ym5, lambda ev, i, h, j, ts: _donchian_n(ev, i, h, j, ts, 20, 2.0),
         pd.Timedelta(minutes=30), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0)),
        ("US30_1H_SWEEP_MID", "US30", u_h1, u_h1, ym5, lambda ev, i, h, j, ts: _us30_sweep(ev, i, h, j, ts, 48, "mid"),
         pd.Timedelta(hours=1), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0)),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# GBP + US30 Strategy Search — Round 2 (Trendo-Simulated)",
        "",
        "Gates: GBP >=$10/mo @0.03 lot; US30 >=$20/mo @0.01 lot. Same costs/protocol as round 1.",
        "",
        "| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | $/mo@targetlot |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, sym, ev, h1, raw5, fn, delta, sess, flat_fn, usd_factor, comm, spreads in specs:
        sim_comm = comm * PIP if sym == "GBP" else comm
        sim_spreads = tuple(s * PIP for s in spreads) if sym == "GBP" else spreads
        trades, span_start, span_end = run_search(name, ev, h1, raw5, fn, delta, sess, flat_fn, 1.0, sim_comm, sim_spreads)
        if sym == "GBP":
            for t in trades:
                t["net_units"] = round(t["net_units"] / PIP, 2)
                t["risk_units"] = round(t["risk_units"] / PIP, 2)
        all_trades.extend(trades)
        report["candidates"][name] = {}
        for spread in spreads:
            sim_spread = spread * PIP if sym == "GBP" else spread
            subset = [t for t in trades if t["spread"] == sim_spread]
            rep = period_report(subset, span_start, span_end, usd_factor)
            report["candidates"][name][str(spread)] = rep
            for period in ("FULL", "IS", "OOS"):
                s = rep[period]
                pf = s["profit_factor"] if s["profit_factor"] is not None else "inf"
                lines.append(
                    f"| {name} | {spread} | {period} | {s['trades']} | {s['trades_per_month']} | {s['win_rate_pct']} | "
                    f"{s['net_r']:+.2f} | {s['expectancy_r']:+.3f} | {pf} | {s['max_drawdown_r']} | {s['usd_per_month']:+.2f} |"
                )
        print(f"{name}: done ({len([t for t in trades if t['spread']==sim_spreads[0]])} base trades)")
    lines.append("")
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "gbp_us30_round2.json").write_text(json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8")
    (outdir / "gbp_us30_round2.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
