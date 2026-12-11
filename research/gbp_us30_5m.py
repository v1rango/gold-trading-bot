"""
5-minute timeframe round for GBP + US30 (user request).

GBP: 5M VWAP pullback (RR1.4 / RR2), 5M sweep RR3 (24h lookback), 5M impulse-fade.
US30: 5M VWAP pullback RR2, 5M Donchian RR2, 5M sweep RR3.
Same costs/protocols/gates as gbp_us30_search rounds 1-2. ALL reported.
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
    _gbp_htf,
    _sess_gbp,
    _sess_us30,
    period_report,
    run_search,
)
from strategies.backtester import resample_ohlcv  # noqa: E402


def _htf_loose(h1, j):
    if j < 205:
        return None
    r = h1.iloc[j]
    if any(pd.isna(r[c]) for c in ("close", "ema_20", "ema_50")):
        return None
    if r["close"] > r["ema_50"] and r["ema_20"] > r["ema_50"]:
        return "BUY"
    if r["close"] < r["ema_50"] and r["ema_20"] < r["ema_50"]:
        return "SELL"
    return None


def _pb5(ev, i, h1, j, ts, htf_fn, sl_mult, rr, min_sl_units, unit):
    d = htf_fn(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    cols = ("atr", "adx", "ema_20", "vwap", "rsi", "rsi_7", "osc_k", "osc_d")
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in cols) or float(r["adx"]) < 20:
        return None
    atr = float(r["atr"])
    sl_dist = max(sl_mult * atr, min_sl_units * unit)
    if d == "BUY" and float(r["close"]) > float(r["open"]) and float(r["rsi"]) < 62 and float(r["close"]) > float(r["vwap"]):
        touch = min(float(r["low"]), float(p["low"])) <= float(r["ema_20"]) + 0.35 * atr
        cross = p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"] and float(r["osc_k"]) < 55
        r7 = float(p["rsi_7"]) < 38 and float(r["rsi_7"]) > float(p["rsi_7"])
        if touch and (cross or r7):
            return "BUY", sl_dist, float(r["close"]) + rr * sl_dist, None
    if d == "SELL" and float(r["close"]) < float(r["open"]) and float(r["rsi"]) > 38 and float(r["close"]) < float(r["vwap"]):
        touch = max(float(r["high"]), float(p["high"])) >= float(r["ema_20"]) - 0.35 * atr
        cross = p["osc_k"] >= p["osc_d"] and r["osc_k"] < r["osc_d"] and float(r["osc_k"]) > 45
        r7 = float(p["rsi_7"]) > 62 and float(r["rsi_7"]) < float(p["rsi_7"])
        if touch and (cross or r7):
            return "SELL", sl_dist, float(r["close"]) - rr * sl_dist, None
    return None


def _sweep5(ev, i, h1, j, ts, lookback, unit, min_sl_units):
    if i < lookback + 2:
        return None
    r = ev.iloc[i]
    if any(pd.isna(r[c]) for c in ("atr", "adx", "rsi", "vol_sma20")):
        return None
    if float(r["adx"]) > 35:
        return None
    if float(r["vol_sma20"]) <= 0 or float(r["volume"]) < 1.10 * float(r["vol_sma20"]):
        return None
    prev = ev.iloc[i - lookback:i]
    prev_hi, prev_lo = float(prev["high"].max()), float(prev["low"].min())
    close, open_ = float(r["close"]), float(r["open"])
    sl_dist = max(min_sl_units * unit, 1.2 * float(r["atr"]))
    if float(r["high"]) > prev_hi and close < prev_hi and close < open_ and float(r["rsi"]) > 55:
        return "SELL", sl_dist, close - 3.0 * sl_dist, None
    if float(r["low"]) < prev_lo and close > prev_lo and close > open_ and float(r["rsi"]) < 45:
        return "BUY", sl_dist, close + 3.0 * sl_dist, None
    return None


def _impulse_fade5(ev, i, h1, j, ts, buf_units, unit, max_risk_units):
    if i < 16:
        return None
    r = ev.iloc[i]
    if pd.isna(r["atr"]):
        return None
    for e in range(i - 1, i - 5, -1):
        atr_e = float(ev.iloc[e]["atr"])
        if pd.isna(atr_e) or atr_e <= 0:
            continue
        move = float(ev.iloc[e]["close"]) - float(ev.iloc[e - 12]["close"])
        if abs(move) < 2.5 * atr_e:
            continue
        up = move > 0
        extreme = float(ev.iloc[e]["high"]) if up else float(ev.iloc[e]["low"])
        seg = ev.iloc[e + 1:i + 1]
        if seg.empty or (float(seg["high"].max()) - float(seg["low"].min())) > 1.2 * atr_e:
            continue
        target = (float(ev.iloc[e]["close"]) + float(ev.iloc[e - 12]["close"])) / 2
        if up:
            if float(seg["close"].max()) > extreme + 2 * unit:
                continue
            if not (float(r["close"]) < float(r["open"]) and float(r["close"]) < float(ev.iloc[i - 1]["close"])):
                continue
            sl = extreme + buf_units * unit
            risk = (sl - float(r["close"])) / unit
            reward = (float(r["close"]) - target) / unit
            if risk <= 0 or risk > max_risk_units or reward < 1.0 * risk:
                continue
            return "SELL", risk * unit, target, None
        else:
            if float(seg["close"].min()) < extreme - 2 * unit:
                continue
            if not (float(r["close"]) > float(r["open"]) and float(r["close"]) > float(ev.iloc[i - 1]["close"])):
                continue
            sl = extreme - buf_units * unit
            risk = (float(r["close"]) - sl) / unit
            reward = (target - float(r["close"])) / unit
            if risk <= 0 or risk > max_risk_units or reward < 1.0 * risk:
                continue
            return "BUY", risk * unit, target, None
    return None


def _donchian5(ev, i, h1, j, ts):
    if i < 25:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx")) or float(r["adx"]) < 18:
        return None
    win = ev.iloc[i - 20:i]
    rh, rl = float(win["high"].max()), float(win["low"].min())
    sl_dist = max(10.0, 1.5 * float(r["atr"]))
    if float(p["close"]) <= rh and float(r["close"]) > rh and float(r["close"]) > float(r["open"]):
        return "BUY", sl_dist, float(r["close"]) + 2.0 * sl_dist, None
    if float(p["close"]) >= rl and float(r["close"]) < rl and float(r["close"]) < float(r["open"]):
        return "SELL", sl_dist, float(r["close"]) - 2.0 * sl_dist, None
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="GBP/US30 5-minute round")
    ap.add_argument("--gbp-m5", default=str(REPO_ROOT / "mt5_data" / "GBPUSD_o_M5.csv.gz"))
    ap.add_argument("--ym-m5", default=str(REPO_ROOT / "mt5_data" / "YM_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    args = ap.parse_args()

    gbp5 = load_m5(Path(args.gbp_m5))
    ym5 = load_m5(Path(args.ym_m5))
    g_h1 = _prep(resample_ohlcv(gbp5, "1h"))
    g_5 = _prep(gbp5.copy())
    u_h1 = _prep(resample_ohlcv(ym5, "1h"))
    u_5 = _prep(ym5.copy())
    print(f"GBP5 bars={len(g_5)} | YM5 bars={len(u_5)}")

    specs = [
        ("GBP5M_PB_RR14", "GBP", g_5, g_h1, gbp5, lambda ev, i, h, j, ts: _pb5(ev, i, h, j, ts, _gbp_htf, 1.8, 1.4, 8.0, PIP),
         pd.Timedelta(minutes=5), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 30),
        ("GBP5M_PB_RR2", "GBP", g_5, g_h1, gbp5, lambda ev, i, h, j, ts: _pb5(ev, i, h, j, ts, _gbp_htf, 1.8, 2.0, 8.0, PIP),
         pd.Timedelta(minutes=5), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 30),
        ("GBP5M_SWEEP_RR3", "GBP", g_5, g_h1, gbp5, lambda ev, i, h, j, ts: _sweep5(ev, i, h, j, ts, 288, PIP, 8.0),
         pd.Timedelta(minutes=5), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 60),
        ("GBP5M_IMPF", "GBP", g_5, g_h1, gbp5, lambda ev, i, h, j, ts: _impulse_fade5(ev, i, h, j, ts, 5.0, PIP, 30.0),
         pd.Timedelta(minutes=5), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 60),
        ("US30_5M_PB_RR2", "US30", u_5, u_h1, ym5, lambda ev, i, h, j, ts: _pb5(ev, i, h, j, ts, _htf_loose, 1.8, 2.0, 10.0, 1.0),
         pd.Timedelta(minutes=5), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0), 30),
        ("US30_5M_DONCH_RR2", "US30", u_5, u_h1, ym5, _donchian5,
         pd.Timedelta(minutes=5), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0), 60),
        ("US30_5M_SWEEP_RR3", "US30", u_5, u_h1, ym5, lambda ev, i, h, j, ts: _sweep5(ev, i, h, j, ts, 288, 1.0, 10.0),
         pd.Timedelta(minutes=5), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0), 60),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# GBP + US30 — 5-Minute Round (Trendo-Simulated)",
        "",
        "Gates: GBP >=$10/mo @0.03 lot; US30 >=$20/mo @0.01 lot. Same costs/protocol as prior rounds.",
        "",
        "| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | $/mo@targetlot |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, sym, ev, h1, raw5, fn, delta, sess, flat_fn, usd_factor, comm, spreads, cd in specs:
        sim_comm = comm * PIP if sym == "GBP" else comm
        sim_spreads = tuple(s * PIP for s in spreads) if sym == "GBP" else spreads
        trades, span_start, span_end = run_search(
            name, ev, h1, raw5, fn, delta, sess, flat_fn, 1.0, sim_comm, sim_spreads, cooldown_min=cd
        )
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
    (outdir / "gbp_us30_5m.json").write_text(json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8")
    (outdir / "gbp_us30_5m.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
