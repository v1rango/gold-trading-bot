"""
Stage-2 round 6: user's discretionary impulse-fade idea, formalized.

Original idea (discretionary, no fixed target): when price suddenly moves a lot
within one hour on the 15M timeframe and then goes into a range, trade
counter-trend.

Formalization (predefined, no parameter search):
  - Impulse: |close[e] - close[e-4]| >= 2.5 * ATR15[e] over 4x15M bars (1 hour).
  - Range: bars e+1..i (1-4 bars) span <= 1.2 * ATR15[e] and no close beyond the
    impulse extreme (+2p tolerance).
  - Confirmation: current bar i closes against the impulse (bearish after up-move,
    bullish after down-move).
  - Entry: counter-trend at bar i close. SL beyond impulse extreme + buffer
    (5p EUR / 8p GBP), risk cap 30p. Target: 50% retracement of the impulse move
    (midpoint between close[e-4] and close[e]); require reward >= 1.0 x risk.

Same Trendo simulation/protocol as rounds 1-5. ALL results reported.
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
from stage2_round2 import run_candidate  # noqa: E402
from strategies.backtester import resample_ohlcv  # noqa: E402
from strategies.indicators import calculate_indicators  # noqa: E402


def _impulse_fade(ev: pd.DataFrame, i: int, h1, j, ts, oj, buf_pips: float, max_risk: float):
    if i < 10:
        return None
    r = ev.iloc[i]
    if any(pd.isna(r[c]) for c in ("atr", "adx")):
        return None
    for e in range(i - 1, i - 5, -1):
        if e < 4:
            continue
        atr_e = float(ev.iloc[e]["atr"])
        if pd.isna(atr_e) or atr_e <= 0:
            continue
        move_pips = (float(ev.iloc[e]["close"]) - float(ev.iloc[e - 4]["close"])) / PIP
        if abs(move_pips) < 2.5 * atr_e / PIP:
            continue
        up = move_pips > 0
        extreme = float(ev.iloc[e]["high"]) if up else float(ev.iloc[e]["low"])
        seg = ev.iloc[e + 1:i + 1]
        if seg.empty:
            continue
        span_pips = (float(seg["high"].max()) - float(seg["low"].min())) / PIP
        if span_pips > 1.2 * atr_e / PIP:
            continue
        if up:
            if float(seg["close"].max()) > extreme + 2 * PIP:
                continue
            if not (float(r["close"]) < float(r["open"]) and float(r["close"]) < float(ev.iloc[i - 1]["close"])):
                continue
            sl_px = extreme + buf_pips * PIP
            risk = (sl_px - float(r["close"])) / PIP
            target = (float(ev.iloc[e]["close"]) + float(ev.iloc[e - 4]["close"])) / 2
            reward = (float(r["close"]) - target) / PIP
            direction = "SELL"
        else:
            if float(seg["close"].min()) < extreme - 2 * PIP:
                continue
            if not (float(r["close"]) > float(r["open"]) and float(r["close"]) > float(ev.iloc[i - 1]["close"])):
                continue
            sl_px = extreme - buf_pips * PIP
            risk = (float(r["close"]) - sl_px) / PIP
            target = (float(ev.iloc[e]["close"]) + float(ev.iloc[e - 4]["close"])) / 2
            reward = (target - float(r["close"])) / PIP
            direction = "BUY"
        if risk <= 0 or risk > max_risk or reward < 1.0 * risk:
            continue
        return direction, risk, reward / risk, None
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage-2 round-6 impulse-fade backtests")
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

    # median ATR15 in pips, to report the effective impulse threshold
    med_atr = {
        "EUR/USD": float(eur_15["atr"].median()) / PIP,
        "GBP/USD": float(gbp_15["atr"].median()) / PIP,
    }

    specs = [
        ("EUR15_IMPF", "EUR/USD", eur_15, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _impulse_fade(ev, i, h, j, ts, oj, 5.0, 30.0),
         pd.Timedelta(minutes=15), 7, 16, 60),
        ("GBP15_IMPF", "GBP/USD", gbp_15, gbp_h1, gbp5,
         lambda ev, i, h, j, ts, oj: _impulse_fade(ev, i, h, j, ts, oj, 8.0, 30.0),
         pd.Timedelta(minutes=15), 7, 17, 60),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}, "median_atr15_pips": med_atr,
                    "impulse_threshold_pips": {k: round(2.5 * v, 1) for k, v in med_atr.items()}}
    lines = [
        "# Stage-2 Round-6: User Impulse-Fade Idea (Trendo-Simulated)",
        "",
        "Formalized: 1h impulse >=2.5xATR15 on 15M, then range (span<=1.2xATR15) + counter close, "
        "fade to 50% impulse retracement. SL beyond impulse extreme (+5p EUR/+8p GBP), risk<=30p.",
        f"Median ATR15: EUR {med_atr['EUR/USD']:.1f}p, GBP {med_atr['GBP/USD']:.1f}p "
        f"(=> typical impulse threshold ~{2.5*med_atr['EUR/USD']:.0f}p EUR / ~{2.5*med_atr['GBP/USD']:.0f}p GBP per hour).",
        "Same costs/protocol as rounds 1-5. ALL results reported.",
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
    (outdir / "stage2_round6.json").write_text(
        json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8"
    )
    (outdir / "stage2_round6.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
