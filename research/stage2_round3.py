"""
Stage-2 round 3: structural filters for GBP + frequency booster for EUR.

Round-2 best: EUR30_PB_XCF (IS PF 1.05 / OOS 1.28 @0.5p, 3.2/mo) - passes
profitability in all periods but low frequency. All GBP variants failed.

Round-3 candidates (one structural change each):
  GBP30_PB_4H    : GBP30_PB + 4H trend confirmation (EMA50>200 & close side)
  GBP15_PB_DAY   : GBP15_PB + day-range position filter (buy only if price in
                    upper 40% of day's range so far; sell mirror)
  GBP1H_PB       : NEW - 1H EMA20 pullback in EMA50>200 trend (cooldown 120m)
  EUR30_PB_LOOSE : EUR30_PB without EMA200 strictness (frequency booster)
  EUR15_PB_MTF   : EUR15_PB + 30M trend alignment confirmation
  EUR30_XCF_RR20 : EUR30_PB_XCF with RR 2.0

Same Trendo simulation/protocol as rounds 1-2. ALL results reported.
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
from stage2_candidates import (  # noqa: E402
    _eur15_pullback,
    _eur30_pullback,
    _gbp15_pullback,
    _gbp30_pullback,
    _htf_eur_loose,
    _htf_gbp,
)
from stage2_round2 import run_candidate  # noqa: E402
from strategies.backtester import resample_ohlcv  # noqa: E402
from strategies.indicators import calculate_indicators  # noqa: E402


def _eur30_loose(ev: pd.DataFrame, i: int, h1: pd.DataFrame, j: int):
    d = _htf_eur_loose(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    cols = ("atr", "adx", "ema_20", "vwap", "rsi", "rsi_7", "osc_k", "osc_d", "stoch_k", "stoch_d")
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in cols):
        return None
    if float(r["atr"]) < 2 * PIP or float(r["adx"]) < 18:
        return None
    if d == "BUY" and r["close"] > r["open"] and r["rsi"] < 60:
        touch = min(r["low"], p["low"]) <= r["ema_20"] + 1.5 * PIP
        osc_x = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"] and r["osc_k"] < 55
        r7 = p["rsi_7"] < 38 and r["rsi_7"] > p["rsi_7"]
        sr = p["stoch_k"] <= p["stoch_d"] and r["stoch_k"] > r["stoch_d"] and r["stoch_k"] < 0.35
        if touch and r["close"] > r["vwap"] and (osc_x or r7 or sr):
            return "BUY", max(1.6 * float(r["atr"]) / PIP, 8.0), 1.5, None
    if d == "SELL" and r["close"] < r["open"] and r["rsi"] > 40:
        touch = max(r["high"], p["high"]) >= r["ema_20"] - 1.5 * PIP
        osc_x = p["osc_k"] >= p["osc_d"] and r["osc_k"] < p["osc_d"] and r["osc_k"] > 45
        r7 = p["rsi_7"] > 62 and r["rsi_7"] < p["rsi_7"]
        sr = p["stoch_k"] >= p["stoch_d"] and r["stoch_k"] < r["stoch_d"] and r["stoch_k"] > 0.65
        if touch and r["close"] < r["vwap"] and (osc_x or r7 or sr):
            return "SELL", max(1.6 * float(r["atr"]) / PIP, 8.0), 1.5, None
    return None


def _gbp1h_pullback(ev: pd.DataFrame, i: int, h1: pd.DataFrame, j: int, bar_ts):
    d = _htf_gbp(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    cols = ("atr", "adx", "ema_20", "vwap", "rsi", "rsi_7", "osc_k", "osc_d")
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in cols):
        return None
    if float(r["adx"]) < 18:
        return None
    sl_pips = max(1.5 * float(r["atr"]) / PIP, 15.0)
    if sl_pips > 40.0:
        return None
    if d == "BUY" and r["close"] > r["open"] and r["rsi"] < 65:
        touch = min(r["low"], p["low"]) <= r["ema_20"] + 2 * PIP
        cross = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"]
        r7 = p["rsi_7"] < 40 and r["rsi_7"] > p["rsi_7"]
        if touch and r["close"] > r["vwap"] and (cross or r7):
            return "BUY", sl_pips, 1.5, None
    if d == "SELL" and r["close"] < r["open"] and r["rsi"] > 35:
        touch = max(r["high"], p["high"]) >= r["ema_20"] - 2 * PIP
        cross = p["osc_k"] >= p["osc_d"] and r["osc_k"] < p["osc_d"]
        r7 = p["rsi_7"] > 60 and r["rsi_7"] < p["rsi_7"]
        if touch and r["close"] < r["vwap"] and (cross or r7):
            return "SELL", sl_pips, 1.5, None
    return None


def make_confirmed(base_fn, other_df, dir_fn, with_bar_ts=False):
    def fn(ev, i, h, j, ts, oj):
        res = base_fn(ev, i, h, j, ts) if with_bar_ts else base_fn(ev, i, h, j)
        if res is None:
            return None
        if oj < 0 or dir_fn(other_df, oj) != res[0]:
            return None
        return res
    return fn


def make_day_filtered(base_fn):
    def fn(ev, i, h, j, ts, oj):
        res = base_fn(ev, i, h, j, ts)
        if res is None:
            return None
        day_start = pd.Timestamp(ts.date())
        lo = int(np.searchsorted(ev.index.values, np.datetime64(day_start)))
        if i - lo < 4:
            return None
        day_hi = float(ev.iloc[lo:i + 1]["high"].max())
        day_lo = float(ev.iloc[lo:i + 1]["low"].min())
        rng = day_hi - day_lo
        if rng <= 0:
            return None
        pos = (float(ev.iloc[i]["close"]) - day_lo) / rng
        if res[0] == "BUY" and pos < 0.6:
            return None
        if res[0] == "SELL" and pos > 0.4:
            return None
        return res
    return fn


def _with_rr(res, rr):
    return None if res is None else (res[0], res[1], rr, res[3])


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage-2 round-3 candidate backtests")
    ap.add_argument("--eur-m5", default=str(REPO_ROOT / "mt5_data" / "EURUSD_o_M5.csv.gz"))
    ap.add_argument("--gbp-m5", default=str(REPO_ROOT / "mt5_data" / "GBPUSD_o_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    args = ap.parse_args()

    eur5 = load_m5(Path(args.eur_m5))
    gbp5 = load_m5(Path(args.gbp_m5))
    eur_h1 = calculate_indicators(resample_ohlcv(eur5, "1h"))
    eur_30 = calculate_indicators(resample_ohlcv(eur5, "30min"))
    eur_15 = calculate_indicators(resample_ohlcv(eur5, "15min"))
    gbp_h1 = calculate_indicators(resample_ohlcv(gbp5, "1h"))
    gbp_30 = calculate_indicators(resample_ohlcv(gbp5, "30min"))
    gbp_15 = calculate_indicators(resample_ohlcv(gbp5, "15min"))
    gbp_4h = calculate_indicators(resample_ohlcv(gbp5, "4h"))

    eur30_xcf_base = make_confirmed(lambda ev, i, h, j: _eur30_pullback(ev, i, h, j), gbp_h1, _htf_eur_loose)

    specs = [
        ("GBP30_PB_4H", "GBP/USD", gbp_30, gbp_h1, gbp5,
         make_confirmed(lambda ev, i, h, j, ts: _gbp30_pullback(ev, i, h, j, ts), gbp_4h, _htf_gbp, with_bar_ts=True),
         pd.Timedelta(minutes=30), 7, 17, 60, gbp_4h, pd.Timedelta(hours=4)),
        ("GBP15_PB_DAY", "GBP/USD", gbp_15, gbp_h1, gbp5,
         make_day_filtered(lambda ev, i, h, j, ts: _gbp15_pullback(ev, i, h, j, ts)),
         pd.Timedelta(minutes=15), 7, 17, 60, None, None),
        ("GBP1H_PB", "GBP/USD", gbp_h1, gbp_h1, gbp5,
         lambda ev, i, h, j, ts, oj: _gbp1h_pullback(ev, i, h, j, ts),
         pd.Timedelta(hours=1), 7, 17, 120, None, None),
        ("EUR30_PB_LOOSE", "EUR/USD", eur_30, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _eur30_loose(ev, i, h, j),
         pd.Timedelta(minutes=30), 7, 16, 45, None, None),
        ("EUR15_PB_MTF", "EUR/USD", eur_15, eur_h1, eur5,
         make_confirmed(lambda ev, i, h, j, ts: _eur15_pullback(ev, i, h, j, ts), eur_30, _htf_eur_loose, with_bar_ts=True),
         pd.Timedelta(minutes=15), 7, 16, 45, eur_30, pd.Timedelta(minutes=30)),
        ("EUR30_XCF_RR20", "EUR/USD", eur_30, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _with_rr(eur30_xcf_base(ev, i, h, j, ts, oj), 2.0),
         pd.Timedelta(minutes=30), 7, 16, 45, gbp_h1, pd.Timedelta(hours=1)),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# Stage-2 Round-3 Candidate Backtests (Trendo-Simulated)",
        "",
        "Structural-filter variants. ALL reported; same costs/protocol as rounds 1-2.",
        "Gate: combined >=45/month and OOS-profitable at stressed 0.5p spread.",
        "",
        "| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | Net$@0.01 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    base_monthly = {}
    for name, symbol, ev, h1, raw5, fn, delta, ws, we, cd, other, odelta in specs:
        trades, span_start, span_end = run_candidate(
            name, symbol, ev, h1, raw5, fn, delta, ws, we, cd, other_df=other, other_delta=odelta
        )
        all_trades.extend(trades)
        report["candidates"][name] = {}
        for spread in SPREAD_SCENARIOS:
            subset = [t for t in trades if t["spread_pips"] == spread]
            rep = period_report(subset, span_start, span_end)
            report["candidates"][name][str(spread)] = rep
            if spread == SPREAD_SCENARIOS[0]:
                base_monthly[name] = rep["FULL"]["trades_per_month"]
            for period in ("FULL", "IS", "OOS"):
                s = rep[period]
                pf = s["profit_factor"] if s["profit_factor"] is not None else "inf"
                lines.append(
                    f"| {name} | {spread} | {period} | {s['trades']} | {s['trades_per_month']} | {s['win_rate_pct']} | "
                    f"{s['net_r']:+.2f} | {s['expectancy_r']:+.3f} | {pf} | {s['max_drawdown_r']} | {s['net_usd_0.01_lot']:+.2f} |"
                )
        print(f"{name}: done ({len([t for t in trades if t['spread_pips']==0.2])} base trades)")

    lines.append("")
    lines.append("## Base-scenario (0.2p) frequency by candidate")
    lines.append("")
    for n, m in base_monthly.items():
        lines.append(f"- {n}: {m}/month")
    lines.append("")

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "stage2_round3.json").write_text(
        json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8"
    )
    (outdir / "stage2_round3.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
