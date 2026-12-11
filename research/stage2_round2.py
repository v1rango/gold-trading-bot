"""
Stage-2 round 2: targeted variants based on round-1 diagnostics.

Round-1 findings (stage2_candidates.md):
  - EUR30_PB: OOS strong (PF 1.41 @0.2p) but IS ~1.0 and only 3.8/mo.
  - EUR15_PB: rejected (PF 0.77). GBP30_PB: OOS collapse (0.73). GBP30_BO: rejected (0.80).
  - GBP15_PB: 21/mo but weak (FULL PF 0.96, OOS 1.07 @0.2p).

Round-2 variants (each tests ONE change vs its round-1 parent):
  EUR30_PB_RR20  : RR 1.5 -> 2.0 (same signals)
  EUR30_PB_XCF   : + GBP/USD H1 loose-trend confirmation (same direction)
  EUR30_PB_NY    : NY window only (12-16 UTC)
  GBP15_PB_RR20  : RR 1.5 -> 2.0
  GBP15_PB_XCF   : + EUR/USD H1 loose-trend confirmation
  GBP15_PB_NY    : window 12-17 UTC
  EUR15_PB_RR20  : RR 2.0 diagnostic (round-1 parent was PF 0.77 @RR1.5)
  EUR_FADE       : NEW family - Asia-range sweep fade (countertrend to VWAP)
  GBP_FADE       : NEW family - same fade logic on GBP/USD

Same Trendo simulation as baseline/round-1. ALL results reported.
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

from baseline_backtest import (  # noqa: E402
    COMMISSION_PIPS,
    PIP,
    SPREAD_SCENARIOS,
    _first_bar_at_or_after,
    _flat_deadline_utc,
    load_m5,
    period_report,
    simulate_exit,
)
from stage2_candidates import (  # noqa: E402
    _eur15_pullback,
    _eur30_pullback,
    _gbp15_pullback,
    _htf_eur_loose,
)
from strategies.backtester import resample_ohlcv  # noqa: E402
from strategies.indicators import calculate_indicators  # noqa: E402


def _with_rr(res, rr):
    if res is None:
        return None
    return res[0], res[1], rr, res[3]


def _other_dir(other: pd.DataFrame, oj: int):
    if oj < 60 or oj >= len(other):
        return None
    return _htf_eur_loose(other, oj)


def _fade(ev: pd.DataFrame, i: int, h1: pd.DataFrame, j: int, bar_ts, sl_buf_pips: float, max_sl: float):
    """Asia (00:00-07:00 UTC) range sweep fade on 30M closes, target = VWAP."""
    if i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx", "vwap")):
        return None
    day_start = pd.Timestamp(bar_ts.date())
    lo = int(np.searchsorted(ev.index.values, np.datetime64(day_start)))
    hi = int(np.searchsorted(ev.index.values, np.datetime64(day_start + pd.Timedelta(hours=7))))
    if hi - lo < 10 or i < hi:
        return None
    rh = float(ev.iloc[lo:hi]["high"].max())
    rl = float(ev.iloc[lo:hi]["low"].min())
    if not (8.0 <= (rh - rl) / PIP <= 60.0):
        return None
    close = float(r["close"])
    # Sweep up then close back inside -> fade SELL toward VWAP/midpoint zone
    if r["high"] > rh and close < rh and close < float(p["close"]) and close > float(r["vwap"]):
        sl_px = float(r["high"]) + sl_buf_pips * PIP
        risk_pips = (sl_px - close) / PIP
        reward_pips = (close - float(r["vwap"])) / PIP
        if risk_pips <= 0 or risk_pips > max_sl or reward_pips < 1.2 * risk_pips:
            return None
        return "SELL", risk_pips, reward_pips / risk_pips, f"{bar_ts.date()}:FADEDN"
    if r["low"] < rl and close > rl and close > float(p["close"]) and close < float(r["vwap"]):
        sl_px = float(r["low"]) - sl_buf_pips * PIP
        risk_pips = (close - sl_px) / PIP
        reward_pips = (float(r["vwap"]) - close) / PIP
        if risk_pips <= 0 or risk_pips > max_sl or reward_pips < 1.2 * risk_pips:
            return None
        return "BUY", risk_pips, reward_pips / risk_pips, f"{bar_ts.date()}:FADEUP"
    return None


def run_candidate(name, symbol, eval_df, h1_df, df5_raw, fn, delta, win_start, win_end, cooldown_min,
                  other_df=None, other_delta=None):
    idx5 = df5_raw.index
    h1_vals = h1_df.index.values
    other_vals = other_df.index.values if other_df is not None else None
    trades: list[dict] = []
    busy_until = None
    last_by_dir: dict[str, pd.Timestamp] = {}
    fired: set[str] = set()
    warmup = 260
    for pos in range(warmup, len(eval_df)):
        bar_ts = eval_df.index[pos]
        t_eval = bar_ts + delta
        if t_eval.weekday() >= 5 or not (win_start <= t_eval.hour < win_end):
            continue
        if busy_until is not None and t_eval <= busy_until:
            continue
        j = int(np.searchsorted(h1_vals, np.datetime64(t_eval - pd.Timedelta(hours=1)), side="right")) - 1
        if j < 205:
            continue
        oj = -1
        if other_vals is not None:
            od = other_delta if other_delta is not None else pd.Timedelta(hours=1)
            oj = int(np.searchsorted(other_vals, np.datetime64(t_eval - od), side="right")) - 1
        res = fn(eval_df, pos, h1_df, j, bar_ts, oj)
        if res is None:
            continue
        direction, sl_pips_dist, rr, session_key = res
        if session_key and session_key in fired:
            continue
        last = last_by_dir.get(direction)
        if last is not None and (t_eval - last) < pd.Timedelta(minutes=cooldown_min):
            continue
        close_px = float(eval_df.iloc[pos]["close"])
        sl_dist = sl_pips_dist * PIP
        sl_price = close_px - sl_dist if direction == "BUY" else close_px + sl_dist
        tp_price = close_px + rr * sl_dist if direction == "BUY" else close_px - rr * sl_dist
        fill_pos = _first_bar_at_or_after(idx5, t_eval)
        if fill_pos >= len(idx5):
            break
        fill_raw = float(df5_raw.iloc[fill_pos]["open"])
        deadline = _flat_deadline_utc(t_eval)
        end_pos = min(len(idx5), _first_bar_at_or_after(idx5, deadline) + 1)
        future = df5_raw.iloc[fill_pos:end_pos]
        if future.empty:
            continue
        if session_key:
            fired.add(session_key)
        last_by_dir[direction] = t_eval
        busy_until = None
        for spread_pips in SPREAD_SCENARIOS:
            entry_fill = fill_raw + spread_pips * PIP if direction == "BUY" else fill_raw
            risk_pips = abs(entry_fill - sl_price) / PIP
            if risk_pips <= 0:
                continue
            exit_ts, exit_px, outcome = simulate_exit(
                direction, fill_raw, sl_price, tp_price, spread_pips, future, deadline
            )
            gross_pips = ((exit_px - entry_fill) if direction == "BUY" else (entry_fill - exit_px)) / PIP
            net_pips = gross_pips - COMMISSION_PIPS
            trades.append({
                "candidate": name, "symbol": symbol, "spread_pips": spread_pips,
                "entry_time": str(t_eval), "exit_time": str(exit_ts),
                "direction": direction, "outcome": outcome,
                "net_pips": round(net_pips, 2), "pnl_r": round(net_pips / risk_pips, 4),
                "risk_pips": round(risk_pips, 2),
            })
            if spread_pips == SPREAD_SCENARIOS[0]:
                busy_until = exit_ts
    return trades, eval_df.index[warmup] + delta, eval_df.index[-1] + delta


# --- adapters: (ev, i, h1, j, bar_ts, oj) -> result|None ---
def f_eur30_rr20(ev, i, h, j, ts, oj):
    return _with_rr(_eur30_pullback(ev, i, h, j), 2.0)


def f_eur30_xcf(ev, i, h, j, ts, oj, other=None):
    res = _eur30_pullback(ev, i, h, j)
    if res is None:
        return None
    return res  # cross-check applied in wrapper below via closure factory


def make_xcf(base_fn, other_df):
    def fn(ev, i, h, j, ts, oj):
        res = base_fn(ev, i, h, j)
        if res is None:
            return None
        od = _other_dir(other_df, oj) if oj >= 0 else None
        if od != res[0]:
            return None
        return res
    return fn


def f_gbp15_rr20(ev, i, h, j, ts, oj):
    return _with_rr(_gbp15_pullback(ev, i, h, j, ts), 2.0)


def f_eur15_rr20(ev, i, h, j, ts, oj):
    return _with_rr(_eur15_pullback(ev, i, h, j, ts), 2.0)


def f_eur_fade( eur30_ref):
    def fn(ev, i, h, j, ts, oj):
        return _fade(ev, i, h, j, ts, sl_buf_pips=5.0, max_sl=25.0)
    return fn


def f_gbp_fade(ev, i, h, j, ts, oj):
    return _fade(ev, i, h, j, ts, sl_buf_pips=8.0, max_sl=35.0)


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage-2 round-2 candidate backtests")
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

    specs = [
        ("EUR30_PB_RR20", "EUR/USD", eur_30, eur_h1, eur5, f_eur30_rr20, pd.Timedelta(minutes=30), 7, 16, 45, None),
        ("EUR30_PB_XCF", "EUR/USD", eur_30, eur_h1, eur5, make_xcf(lambda ev, i, h, j: _eur30_pullback(ev, i, h, j), gbp_h1), pd.Timedelta(minutes=30), 7, 16, 45, gbp_h1),
        ("EUR30_PB_NY", "EUR/USD", eur_30, eur_h1, eur5, lambda ev, i, h, j, ts, oj: _eur30_pullback(ev, i, h, j), pd.Timedelta(minutes=30), 12, 16, 45, None),
        ("EUR15_PB_RR20", "EUR/USD", eur_15, eur_h1, eur5, f_eur15_rr20, pd.Timedelta(minutes=15), 7, 16, 45, None),
        ("EUR_FADE", "EUR/USD", eur_30, eur_h1, eur5, f_eur_fade(eur_30), pd.Timedelta(minutes=30), 7, 14, 45, None),
        ("GBP15_PB_RR20", "GBP/USD", gbp_15, gbp_h1, gbp5, f_gbp15_rr20, pd.Timedelta(minutes=15), 7, 17, 60, None),
        ("GBP15_PB_XCF", "GBP/USD", gbp_15, gbp_h1, gbp5, make_xcf(lambda ev, i, h, j, ts=None: _gbp15_pullback(ev, i, h, j, ts), eur_h1), pd.Timedelta(minutes=15), 7, 17, 60, eur_h1),
        ("GBP15_PB_NY", "GBP/USD", gbp_15, gbp_h1, gbp5, lambda ev, i, h, j, ts, oj: _gbp15_pullback(ev, i, h, j, ts), pd.Timedelta(minutes=15), 12, 17, 60, None),
        ("GBP_FADE", "GBP/USD", gbp_30, gbp_h1, gbp5, f_gbp_fade, pd.Timedelta(minutes=30), 7, 14, 60, None),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# Stage-2 Round-2 Candidate Backtests (Trendo-Simulated)",
        "",
        "One-change variants of round-1 parents + new fade family. ALL reported; same costs/protocol as round 1.",
        "Gate: combined >=45/month and OOS-profitable at stressed 0.5p spread.",
        "",
        "| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | Net$@0.01 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    base_monthly = {}
    for name, symbol, ev, h1, raw5, fn, delta, ws, we, cd, other in specs:
        trades, span_start, span_end = run_candidate(name, symbol, ev, h1, raw5, fn, delta, ws, we, cd, other_df=other)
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
    (outdir / "stage2_round2.json").write_text(
        json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8"
    )
    (outdir / "stage2_round2.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
