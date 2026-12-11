"""
Stage-2 round 4 (final research round): Donchian breakout + London open-drive families.

  EUR15_BO      : 15M Donchian-20 breakout close, H1 loose trend aligned.
  GBP15_BO_DAY  : GBP 15M Donchian-20 breakout + H1 EMA50>200 trend + day-range position.
  EUR15_OD      : London open-drive (07-08 UTC first hour direction) + 15M BB-dip pullback 08-12 UTC.
  GBP15_OD      : same open-drive logic on GBP/USD.

Same Trendo simulation/protocol as rounds 1-3. ALL results reported.
Research budget note: rounds 1-4 test ~23 predefined candidates; further
searching on the same data would mainly harvest overfitting. Whatever passes
here is integrated; frequency shortfall vs the 45/mo target is reported honestly.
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

from baseline_backtest import PIP, SPREAD_SCENARIOS, load_m5, period_report  # noqa: E402
from stage2_candidates import _htf_eur_loose, _htf_gbp, _pb15  # noqa: E402
from stage2_round2 import run_candidate  # noqa: E402
from strategies.backtester import resample_ohlcv  # noqa: E402
from strategies.indicators import calculate_indicators  # noqa: E402


def _donchian(ev: pd.DataFrame, i: int, h1, j, htf_fn, min_sl, max_sl, use_day=False):
    d = htf_fn(h1, j)
    if d is None or i < 22:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx")) or float(r["adx"]) < 18:
        return None
    window = ev.iloc[i - 20:i]
    rh, rl = float(window["high"].max()), float(window["low"].min())
    sl_pips = max(1.5 * float(r["atr"]) / PIP, min_sl)
    if sl_pips > max_sl:
        return None
    day_pos = None
    if use_day:
        ts = ev.index[i]
        lo = int(np.searchsorted(ev.index.values, np.datetime64(pd.Timestamp(ts.date()))))
        dh = float(ev.iloc[lo:i + 1]["high"].max())
        dl = float(ev.iloc[lo:i + 1]["low"].min())
        day_pos = (float(r["close"]) - dl) / (dh - dl) if dh > dl else None
        if day_pos is None:
            return None
    if d == "BUY" and r["close"] > rh and r["close"] > r["open"] and p["close"] <= rh:
        if use_day and day_pos < 0.6:
            return None
        return "BUY", sl_pips, 1.5, None
    if d == "SELL" and r["close"] < rl and r["close"] < r["open"] and p["close"] >= rl:
        if use_day and day_pos > 0.4:
            return None
        return "SELL", sl_pips, 1.5, None
    return None


def _open_drive(ev: pd.DataFrame, i: int, h1, j, htf_fn, min_sl, max_sl):
    bar_ts = ev.index[i]
    # First London hour 07:00-08:00 on the eval frame
    day7 = pd.Timestamp(bar_ts.date()).replace(hour=7)
    lo = int(np.searchsorted(ev.index.values, np.datetime64(day7)))
    hi = int(np.searchsorted(ev.index.values, np.datetime64(day7 + pd.Timedelta(hours=1))))
    if hi - lo < 4 or i < hi:
        return None
    hour = ev.iloc[lo:hi]
    move_pips = (float(hour.iloc[-1]["close"]) - float(hour.iloc[0]["open"])) / PIP
    hr_hi, hr_lo = float(hour["high"].max()), float(hour["low"].min())
    if move_pips > 10 and float(hour.iloc[-1]["close"]) >= hr_hi - 0.2 * (hr_hi - hr_lo):
        drive = "BUY"
    elif move_pips < -10 and float(hour.iloc[-1]["close"]) <= hr_lo + 0.2 * (hr_hi - hr_lo):
        drive = "SELL"
    else:
        return None

    def gated(h, jj):
        d = htf_fn(h, jj)
        return d if d == drive else None

    return _pb15(ev, i, h1, j, gated, min_sl, max_sl)


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage-2 round-4 candidate backtests")
    ap.add_argument("--eur-m5", default=str(REPO_ROOT / "mt5_data" / "EURUSD_o_M5.csv.gz"))
    ap.add_argument("--gbp-m5", default=str(REPO_ROOT / "mt5_data" / "GBPUSD_o_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    args = ap.parse_args()

    eur5 = load_m5(Path(args.eur_m5))
    gbp5 = load_m5(Path(args.gbp_m5))
    eur_h1 = calculate_indicators(resample_ohlcv(eur5, "1h"))
    eur_15 = calculate_indicators(resample_ohlcv(eur5, "15min"))
    gbp_h1 = calculate_indicators(resample_ohlcv(gbp5, "1h"))
    gbp_15 = calculate_indicators(resample_ohlcv(gbp5, "15min"))

    specs = [
        ("EUR15_BO", "EUR/USD", eur_15, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _donchian(ev, i, h, j, _htf_eur_loose, 6.0, 30.0, False),
         pd.Timedelta(minutes=15), 7, 16, 45),
        ("GBP15_BO_DAY", "GBP/USD", gbp_15, gbp_h1, gbp5,
         lambda ev, i, h, j, ts, oj: _donchian(ev, i, h, j, _htf_gbp, 8.0, 30.0, True),
         pd.Timedelta(minutes=15), 7, 17, 60),
        ("EUR15_OD", "EUR/USD", eur_15, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _open_drive(ev, i, h, j, _htf_eur_loose, 6.0, 30.0),
         pd.Timedelta(minutes=15), 8, 12, 45),
        ("GBP15_OD", "GBP/USD", gbp_15, gbp_h1, gbp5,
         lambda ev, i, h, j, ts, oj: _open_drive(ev, i, h, j, _htf_gbp, 8.0, 30.0),
         pd.Timedelta(minutes=15), 8, 12, 60),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# Stage-2 Round-4 Candidate Backtests (Trendo-Simulated)",
        "",
        "Final research round: Donchian breakout + London open-drive families. ALL reported.",
        "",
        "| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | Net$@0.01 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, symbol, ev, h1, raw5, fn, delta, ws, we, cd in specs:
        trades, span_start, span_end = run_candidate(name, symbol, ev, h1, raw5, fn, delta, ws, we, cd)
        all_trades.extend(trades)
        report["candidates"][name] = {}
        for spread in SPREAD_SCENARIOS:
            subset = [t for t in trades if t["spread_pips"] == spread]
            rep = period_report(subset, span_start, span_end)
            report["candidates"][name][str(spread)] = rep
            for period in ("FULL", "IS", "OOS"):
                s = rep[period]
                pf = s["profit_factor"] if s["profit_factor"] is not None else "inf"
                lines.append(
                    f"| {name} | {spread} | {period} | {s['trades']} | {s['trades_per_month']} | {s['win_rate_pct']} | "
                    f"{s['net_r']:+.2f} | {s['expectancy_r']:+.3f} | {pf} | {s['max_drawdown_r']} | {s['net_usd_0.01_lot']:+.2f} |"
                )
        print(f"{name}: done ({len([t for t in trades if t['spread_pips']==0.2])} base trades)")

    lines.append("")
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "stage2_round4.json").write_text(
        json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8"
    )
    (outdir / "stage2_round4.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
