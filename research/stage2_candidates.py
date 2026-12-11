"""
Stage-2 candidate strategy research (predefined hypotheses, Trendo-simulated costs).

Candidates (parameter-light, defined before evaluation):
  EUR30_PB : 30M EMA20/VWAP pullback in strict H1 trend (close>EMA200), StochRSI/RSI7 turn.
  EUR15_PB : 15M BB-dip + Stochastic cross pullback in H1 EMA20/50 trend.
  GBP30_PB : 30M EMA20/VWAP pullback in H1 EMA50>EMA200 trend.
  GBP15_PB : 15M BB-dip + Stochastic cross pullback in H1 EMA50>EMA200 trend.
  GBP30_BO : 07:00-09:30 UTC range breakout (30M close) 09:30-12:00, H1 trend aligned.

Shared simulation with baseline: commission 0.6p RT, spread 0.2/0.5/1.0p scenarios,
fill at first 5m open at/after signal-bar close (+/- spread), SL-first intrabar,
flat 23:55 Tehran, one open position per candidate, per-direction cooldown
(EUR 45m / GBP 60m). News blackout not modelled (same limitation as baseline).

Gate (agreed): combined >=45 trades/month, profitable OOS under stressed (0.5p)
costs at 0.01 lot. Candidates are reported ALL (no cherry-picking); selection
for live integration must pass FULL+OOS profitability at stressed spread.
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
from strategies.backtester import resample_ohlcv  # noqa: E402
from strategies.indicators import calculate_indicators  # noqa: E402


def _htf_eur(h1: pd.DataFrame, j: int) -> str | None:
    r = h1.iloc[j]
    if any(pd.isna(r[c]) for c in ("close", "ema_20", "ema_50", "ema_200")):
        return None
    if r["close"] > r["ema_50"] and r["ema_20"] > r["ema_50"] and r["close"] > r["ema_200"]:
        return "BUY"
    if r["close"] < r["ema_50"] and r["ema_20"] < r["ema_50"] and r["close"] < r["ema_200"]:
        return "SELL"
    return None


def _htf_gbp(h1: pd.DataFrame, j: int) -> str | None:
    r = h1.iloc[j]
    if any(pd.isna(r[c]) for c in ("close", "ema_50", "ema_200")):
        return None
    if r["ema_50"] > r["ema_200"] and r["close"] > r["ema_50"]:
        return "BUY"
    if r["ema_50"] < r["ema_200"] and r["close"] < r["ema_50"]:
        return "SELL"
    return None


def _eur30_pullback(ev: pd.DataFrame, i: int, h1: pd.DataFrame, j: int):
    d = _htf_eur(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    cols = ("atr", "adx", "ema_20", "ema_200", "vwap", "rsi", "rsi_7", "osc_k", "osc_d", "stoch_k", "stoch_d")
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in cols):
        return None
    if float(r["atr"]) < 2 * PIP or float(r["adx"]) < 18:
        return None
    if d == "BUY" and r["close"] > r["ema_200"] and r["close"] > r["open"] and r["rsi"] < 60:
        touch = min(r["low"], p["low"]) <= r["ema_20"] + 1.5 * PIP
        osc_x = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"] and r["osc_k"] < 55
        r7 = p["rsi_7"] < 38 and r["rsi_7"] > p["rsi_7"]
        sr = p["stoch_k"] <= p["stoch_d"] and r["stoch_k"] > r["stoch_d"] and r["stoch_k"] < 0.35
        if touch and r["close"] > r["vwap"] and (osc_x or r7 or sr):
            return "BUY", max(1.6 * float(r["atr"]) / PIP, 8.0), 1.5, None
    if d == "SELL" and r["close"] < r["ema_200"] and r["close"] < r["open"] and r["rsi"] > 40:
        touch = max(r["high"], p["high"]) >= r["ema_20"] - 1.5 * PIP
        osc_x = p["osc_k"] >= p["osc_d"] and r["osc_k"] < p["osc_d"] and r["osc_k"] > 45
        r7 = p["rsi_7"] > 62 and r["rsi_7"] < p["rsi_7"]
        sr = p["stoch_k"] >= p["stoch_d"] and r["stoch_k"] < r["stoch_d"] and r["stoch_k"] > 0.65
        if touch and r["close"] < r["vwap"] and (osc_x or r7 or sr):
            return "SELL", max(1.6 * float(r["atr"]) / PIP, 8.0), 1.5, None
    return None


def _pb15(ev: pd.DataFrame, i: int, h1: pd.DataFrame, j: int, htf_fn, min_sl_pips: float, max_sl_pips: float):
    d = htf_fn(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    cols = ("atr", "adx", "rsi", "bb_middle", "bb_upper", "bb_lower", "osc_k", "osc_d")
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in cols):
        return None
    if float(r["adx"]) < 18:
        return None
    sl_pips = max(1.5 * float(r["atr"]) / PIP, min_sl_pips)
    if sl_pips > max_sl_pips:
        return None
    if d == "BUY" and r["close"] > r["open"] and r["rsi"] < 62:
        dip = min(p["low"], r["low"]) <= r["bb_middle"] - 0.35 * (r["bb_middle"] - r["bb_lower"])
        cross = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"]
        if dip and cross:
            return "BUY", sl_pips, 1.5, None
    if d == "SELL" and r["close"] < r["open"] and r["rsi"] > 38:
        pop = max(p["high"], r["high"]) >= r["bb_middle"] + 0.35 * (r["bb_upper"] - r["bb_middle"])
        cross = p["osc_k"] >= p["osc_d"] and r["osc_k"] < p["osc_d"]
        if pop and cross:
            return "SELL", sl_pips, 1.5, None
    return None


def _eur15_pullback(ev, i, h1, j, bar_ts):
    res = _pb15(ev, i, h1, j, lambda h, jj: _htf_eur_loose(h, jj), 6.0, 30.0)
    return res


def _htf_eur_loose(h1: pd.DataFrame, j: int) -> str | None:
    r = h1.iloc[j]
    if any(pd.isna(r[c]) for c in ("close", "ema_20", "ema_50")):
        return None
    if r["close"] > r["ema_50"] and r["ema_20"] > r["ema_50"]:
        return "BUY"
    if r["close"] < r["ema_50"] and r["ema_20"] < r["ema_50"]:
        return "SELL"
    return None


def _gbp15_pullback(ev, i, h1, j, bar_ts):
    return _pb15(ev, i, h1, j, _htf_gbp, 8.0, 30.0)


def _gbp30_pullback(ev: pd.DataFrame, i: int, h1: pd.DataFrame, j: int, bar_ts):
    d = _htf_gbp(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    cols = ("atr", "adx", "ema_20", "vwap", "rsi", "rsi_7", "osc_k", "osc_d")
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in cols):
        return None
    if float(r["adx"]) < 18:
        return None
    sl_pips = max(1.5 * float(r["atr"]) / PIP, 10.0)
    if sl_pips > 35.0:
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


def _gbp30_breakout(ev: pd.DataFrame, i: int, h1: pd.DataFrame, j: int, bar_ts):
    d = _htf_gbp(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx")) or float(r["adx"]) < 18:
        return None
    day_start = pd.Timestamp(bar_ts.date()).replace(hour=7)
    # 07:00-09:30 range: 30m bars with open in [07:00, 09:30)
    lo_pos = int(np.searchsorted(ev.index.values, np.datetime64(day_start)))
    hi_pos = int(np.searchsorted(ev.index.values, np.datetime64(day_start + pd.Timedelta(minutes=150))))
    if hi_pos - lo_pos < 5 or i < hi_pos:
        return None
    rh = float(ev.iloc[lo_pos:hi_pos]["high"].max())
    rl = float(ev.iloc[lo_pos:hi_pos]["low"].min())
    if not (8.0 <= (rh - rl) / PIP <= 50.0):
        return None
    sl_pips = max(1.5 * float(r["atr"]) / PIP, 10.0)
    if sl_pips > 35.0:
        return None
    if d == "BUY" and p["close"] <= rh and r["close"] > rh + 1 * PIP and r["close"] > r["open"]:
        return "BUY", sl_pips, 1.5, f"{bar_ts.date()}:LDNBOUP"
    if d == "SELL" and p["close"] >= rl and r["close"] < rl - 1 * PIP and r["close"] < r["open"]:
        return "SELL", sl_pips, 1.5, f"{bar_ts.date()}:LDNBODN"
    return None


def run_candidate(name, symbol, eval_df, h1_df, df5_raw, fn, delta, win_start, win_end, cooldown_min):
    idx5 = df5_raw.index
    h1_vals = h1_df.index.values
    trades: list[dict] = []
    busy_until = None
    last_by_dir: dict[str, pd.Timestamp] = {}
    fired_sessions: set[str] = set()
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
        res = fn(eval_df, pos, h1_df, j, bar_ts)
        if res is None:
            continue
        direction, sl_pips_dist, rr, session_key = res
        if session_key and session_key in fired_sessions:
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
            fired_sessions.add(session_key)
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
    span_start = eval_df.index[warmup] + delta
    span_end = eval_df.index[-1] + delta
    return trades, span_start, span_end


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage-2 candidate backtests")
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
        ("EUR30_PB", "EUR/USD", eur_30, eur_h1, eur5, lambda ev, i, h, j, ts: _eur30_pullback(ev, i, h, j), pd.Timedelta(minutes=30), 7, 16, 45),
        ("EUR15_PB", "EUR/USD", eur_15, eur_h1, eur5, _eur15_pullback, pd.Timedelta(minutes=15), 7, 16, 45),
        ("GBP30_PB", "GBP/USD", gbp_30, gbp_h1, gbp5, _gbp30_pullback, pd.Timedelta(minutes=30), 7, 17, 60),
        ("GBP15_PB", "GBP/USD", gbp_15, gbp_h1, gbp5, _gbp15_pullback, pd.Timedelta(minutes=15), 7, 17, 60),
        ("GBP30_BO", "GBP/USD", gbp_30, gbp_h1, gbp5, _gbp30_breakout, pd.Timedelta(minutes=30), 9, 12, 60),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# Stage-2 Candidate Backtests (Trendo-Simulated)",
        "",
        "Predefined candidates; ALL reported. Costs: commission 0.6p, spread 0.2/0.5/1.0p, "
        "fill next-5m open, SL-first, flat 23:55 Tehran, one position/candidate. News not modelled.",
        "Gate: combined >=45/month and OOS-profitable at stressed 0.5p spread.",
        "",
        "| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | Net$@0.01 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    base_monthly = {}
    for name, symbol, ev, h1, raw5, fn, delta, ws, we, cd in specs:
        trades, span_start, span_end = run_candidate(name, symbol, ev, h1, raw5, fn, delta, ws, we, cd)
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
    lines.append(f"- SUM of candidates (ignoring overlap): {sum(base_monthly.values()):.1f}/month (target >=45 combined live)")
    lines.append("")

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "stage2_candidates.json").write_text(
        json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8"
    )
    (outdir / "stage2_candidates.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
