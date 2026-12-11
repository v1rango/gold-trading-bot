"""
GBP/USD + US30 (Dow) strategy search — user gates:
  GBP: >= $10/month net at 0.01..no, at 0.03 lot  (= ~33 net pips/month after costs)
  US30: >= $20/month net at 0.01 lot (= 2000 net points/month after costs)
Costs: GBP spread 0.2/0.5/1.0 pips + 0.6p commission; US30 spread 3/6/12 pts + $5/lot.
Flat: GBP 23:55 Tehran (20:25 UTC); US30 NY 15:30 same day (sweep variants: +2d optional in A).
ALL candidates reported; IS first 60%, OOS last 40%.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from baseline_backtest import load_m5  # noqa: E402
from btc_search import _prep  # noqa: E402
from strategies.backtester import resample_ohlcv  # noqa: E402

NY_TZ = ZoneInfo("America/New_York")
PIP = 0.0001


# ---------- generic loop (units: GBP=pips via price*PIP conversions inside fns) ----------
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


def run_search(name, ev, h1, raw5, fn, delta, session_ok, flat_fn, unit, commission, spreads,
               cooldown_min=60, warmup=260):
    idx5 = raw5.index
    h1_vals = h1.index.values
    trades: list[dict] = []
    busy_until = None
    last_by_dir: dict = {}
    fired: set = set()
    for pos in range(warmup, len(ev)):
        bar_ts = ev.index[pos]
        t_eval = bar_ts + delta
        if not session_ok(t_eval):
            continue
        if busy_until is not None and t_eval <= busy_until:
            continue
        j = int(np.searchsorted(h1_vals, np.datetime64(t_eval - pd.Timedelta(hours=1)), side="right")) - 1
        if j < 205:
            continue
        res = fn(ev, pos, h1, j, bar_ts)
        if res is None:
            continue
        direction, sl_dist, tp_price, session_key = res
        if session_key and session_key in fired:
            continue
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
        fill_raw = float(raw5.iloc[fill_pos]["open"])
        deadline = flat_fn(t_eval)
        end_pos = min(len(idx5), int(np.searchsorted(idx5.values, np.datetime64(deadline))) + 1)
        future = raw5.iloc[fill_pos:end_pos]
        if future.empty:
            continue
        if session_key:
            fired.add(session_key)
        last_by_dir[direction] = t_eval
        busy_until = None
        for spread in spreads:
            entry_fill = fill_raw + spread if direction == "BUY" else fill_raw
            risk = abs(entry_fill - sl_price)
            if risk <= 0:
                continue
            exit_ts, exit_px, outcome = _simulate(direction, fill_raw, sl_price, tp_price, spread, future, deadline)
            gross = (exit_px - entry_fill) if direction == "BUY" else (entry_fill - exit_px)
            net = gross - commission
            trades.append({
                "candidate": name, "spread": spread,
                "entry_time": str(t_eval), "exit_time": str(exit_ts),
                "direction": direction, "outcome": outcome,
                "net_units": round(net, 4),  # pips for GBP (price/0.0001), points for US30
                "pnl_r": round(net / risk, 4), "risk_units": round(risk, 4),
            })
            if spread == spreads[0]:
                busy_until = exit_ts
    return trades, ev.index[warmup] + delta, ev.index[-1] + delta


def summarize(trades, start, end, usd_factor):
    months = max((end - start) / pd.Timedelta(days=30.44), 0.01)
    rs = [t["pnl_r"] for t in trades]
    eq = pk = mdd = 0.0
    for r in rs:
        eq += r; pk = max(pk, eq); mdd = max(mdd, pk - eq)
    gp = sum(r for r in rs if r > 0); gl = abs(sum(r for r in rs if r < 0))
    net_usd = sum(t["net_units"] for t in trades) * usd_factor
    return {
        "trades": len(rs), "trades_per_month": round(len(rs) / months, 2),
        "win_rate_pct": round(100 * sum(1 for r in rs if r > 0) / len(rs), 1) if rs else 0.0,
        "net_r": round(sum(rs), 2), "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
        "profit_factor": round(gp / gl, 2) if gl > 0 else None,
        "max_drawdown_r": round(mdd, 2),
        "usd_per_month": round(net_usd / months, 2),
        "outcomes": {o: sum(1 for t in trades if t["outcome"] == o) for o in ("TP", "SL", "FLAT", "OPEN_END")},
    }


def period_report(trades, start, end, usd_factor):
    split = start + (end - start) * 0.6
    def subset(lo, hi):
        return [t for t in trades if lo <= pd.Timestamp(t["entry_time"]) < hi]
    return {"FULL": summarize(trades, start, end, usd_factor),
            "IS": summarize(subset(start, split), start, split, usd_factor),
            "OOS": summarize(subset(split, end + pd.Timedelta(seconds=1)), split, end, usd_factor),
            "split_at": str(split)}


# ---------- GBP candidates (returns sl_dist in PRICE units, tp_price) ----------
def _gbp_sweep(ev, i, h1, j, ts, lookback, use_vol, rr_mode, min_sl_pips):
    if i < lookback + 2:
        return None
    r = ev.iloc[i]
    if any(pd.isna(r[c]) for c in ("atr", "adx", "rsi", "vol_sma20")):
        return None
    if float(r["adx"]) > 35 or float(r["atr"]) / float(r["close"]) < 0.0015:
        return None
    if use_vol and (float(r["vol_sma20"]) <= 0 or float(r["volume"]) < 1.10 * float(r["vol_sma20"])):
        return None
    prev = ev.iloc[i - lookback:i]
    prev_hi, prev_lo = float(prev["high"].max()), float(prev["low"].min())
    close, open_ = float(r["close"]), float(r["open"])
    sl_dist = max(min_sl_pips * PIP, 1.2 * float(r["atr"]))
    mid = (prev_hi + prev_lo) / 2
    if float(r["high"]) > prev_hi and close < prev_hi and close < open_ and float(r["rsi"]) > 55:
        if rr_mode == "mid":
            if (close - mid) < 1.5 * sl_dist:
                return None
            return "SELL", sl_dist, mid, None
        return "SELL", sl_dist, close - rr_mode * sl_dist, None
    if float(r["low"]) < prev_lo and close > prev_lo and close > open_ and float(r["rsi"]) < 45:
        if rr_mode == "mid":
            if (mid - close) < 1.5 * sl_dist:
                return None
            return "BUY", sl_dist, mid, None
        return "BUY", sl_dist, close + rr_mode * sl_dist, None
    return None


def _gbp_htf(h1, j):
    if j < 205:
        return None
    r = h1.iloc[j]
    if any(pd.isna(r[c]) for c in ("close", "ema_50", "ema_200")):
        return None
    if r["ema_50"] > r["ema_200"] and r["close"] > r["ema_50"]:
        return "BUY"
    if r["ema_50"] < r["ema_200"] and r["close"] < r["ema_50"]:
        return "SELL"
    return None


def _gbp_pd_breakout(ev, i, h1, j, ts):
    d = _gbp_htf(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx")) or float(r["adx"]) < 18:
        return None
    day = pd.Timestamp(ts.date())
    lo = int(np.searchsorted(ev.index.values, np.datetime64(day - pd.Timedelta(days=1))))
    hi = int(np.searchsorted(ev.index.values, np.datetime64(day)))
    if hi - lo < 40:
        return None
    pdh, pdl = float(ev.iloc[lo:hi]["high"].max()), float(ev.iloc[lo:hi]["low"].min())
    sl_dist = max(1.5 * float(r["atr"]), 10 * PIP)
    if sl_dist > 40 * PIP:
        return None
    if d == "BUY" and float(p["close"]) <= pdh and float(r["close"]) > pdh and float(r["close"]) > float(r["open"]):
        return "BUY", sl_dist, float(r["close"]) + 2.0 * sl_dist, f"{ts.date()}:PDBUP"
    if d == "SELL" and float(p["close"]) >= pdl and float(r["close"]) < pdl and float(r["close"]) < float(r["open"]):
        return "SELL", sl_dist, float(r["close"]) - 2.0 * sl_dist, f"{ts.date()}:PDBDN"
    return None


# ---------- US30 candidates (units = index points) ----------
def _us30_sweep(ev, i, h1, j, ts, lookback, rr_mode):
    if i < lookback + 2:
        return None
    r = ev.iloc[i]
    if any(pd.isna(r[c]) for c in ("atr", "adx", "rsi")):
        return None
    if float(r["adx"]) > 35 or float(r["atr"]) / float(r["close"]) < 0.0012:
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
            return "SELL", sl_dist, mid, None
        return "SELL", sl_dist, close - rr_mode * sl_dist, None
    if float(r["low"]) < prev_lo and close > prev_lo and close > open_ and float(r["rsi"]) < 45:
        if rr_mode == "mid":
            if (mid - close) < 1.5 * sl_dist:
                return None
            return "BUY", sl_dist, mid, None
        return "BUY", sl_dist, close + rr_mode * sl_dist, None
    return None


def _us30_orb(ev, i, h1, j, ts):
    if i < 40 or j < 205:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    r1 = h1.iloc[j]
    if any(pd.isna(r[c]) for c in ("atr", "adx", "vwap")) or float(r["adx"]) < 16:
        return None
    ny = pd.Timestamp(ts).tz_localize("UTC").tz_convert(NY_TZ)
    orb_start_utc = pd.Timestamp(f"{ny.date()} 09:30").tz_localize(NY_TZ).tz_convert("UTC").tz_localize(None)
    orb_end_utc = orb_start_utc + pd.Timedelta(minutes=30)
    lo = int(np.searchsorted(ev.index.values, np.datetime64(orb_start_utc)))
    hi = int(np.searchsorted(ev.index.values, np.datetime64(orb_end_utc)))
    if hi - lo < 2 or i < hi:
        return None
    rh, rl = float(ev.iloc[lo:hi]["high"].max()), float(ev.iloc[lo:hi]["low"].min())
    atr = float(r["atr"])
    if not (0.35 * atr <= rh - rl <= 5.0 * atr):
        return None
    bull = r1["close"] > r1["ema_50"] and r1["ema_20"] > r1["ema_50"]
    bear = r1["close"] < r1["ema_50"] and r1["ema_20"] < r1["ema_50"]
    sl_dist = 1.8 * atr
    if bull and float(p["close"]) <= rh and float(r["close"]) > rh and float(r["close"]) > float(r["open"]) and float(r["close"]) > float(r["vwap"]):
        return "BUY", sl_dist, float(r["close"]) + 1.4 * sl_dist, f"{ny.date()}:ORBUP"
    if bear and float(p["close"]) >= rl and float(r["close"]) < rl and float(r["close"]) < float(r["open"]) and float(r["close"]) < float(r["vwap"]):
        return "SELL", sl_dist, float(r["close"]) - 1.4 * sl_dist, f"{ny.date()}:ORBDN"
    return None


def _us30_donchian(ev, i, h1, j, ts):
    if i < 25:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx")) or float(r["adx"]) < 22:
        return None
    win = ev.iloc[i - 20:i]
    rh, rl = float(win["high"].max()), float(win["low"].min())
    sl_dist = max(10.0, 1.5 * float(r["atr"]))
    if float(p["close"]) <= rh and float(r["close"]) > rh and float(r["close"]) > float(r["open"]):
        return "BUY", sl_dist, float(r["close"]) + 2.0 * sl_dist, None
    if float(p["close"]) >= rl and float(r["close"]) < rl and float(r["close"]) < float(r["open"]):
        return "SELL", sl_dist, float(r["close"]) - 2.0 * sl_dist, None
    return None


def _flat_gbp(t_eval):
    return pd.Timestamp(t_eval.date()).replace(hour=20, minute=25)


def _flat_us30(t_eval):
    ny = pd.Timestamp(t_eval).tz_localize("UTC").tz_convert(NY_TZ)
    return pd.Timestamp(f"{ny.date()} 15:30").tz_localize(NY_TZ).tz_convert("UTC").tz_localize(None)


def _sess_gbp(win_start, win_end):
    return lambda t: t.weekday() < 5 and win_start <= t.hour < win_end


def _sess_us30(t):
    ny = pd.Timestamp(t).tz_localize("UTC").tz_convert(NY_TZ)
    hm = ny.hour * 60 + ny.minute
    return ny.weekday() < 5 and 570 <= hm < 930


def main() -> None:
    ap = argparse.ArgumentParser(description="GBP + US30 strategy search")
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
    u_15 = _prep(resample_ohlcv(ym5, "15min"))
    print(f"GBP M5 {gbp5.index[0]}..{gbp5.index[-1]} | YM M5 {ym5.index[0]}..{ym5.index[-1]}")

    # (name, symbol, ev, h1, raw5, fn, delta, session_ok, flat_fn, unit_factor_to_usd_at_targetlot, commission_units, spreads, target_usd_per_month)
    specs = [
        ("GBP1H_SWEEP_RR3", "GBP", g_h1, g_h1, gbp5, lambda ev, i, h, j, ts: _gbp_sweep(ev, i, h, j, ts, 48, True, 3.0, 10.0),
         pd.Timedelta(hours=1), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 10.0),
        ("GBP1H_SWEEP_MID", "GBP", g_h1, g_h1, gbp5, lambda ev, i, h, j, ts: _gbp_sweep(ev, i, h, j, ts, 48, True, "mid", 10.0),
         pd.Timedelta(hours=1), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 10.0),
        ("GBP1H_SWEEP_RR3_NOVOL", "GBP", g_h1, g_h1, gbp5, lambda ev, i, h, j, ts: _gbp_sweep(ev, i, h, j, ts, 48, False, 3.0, 10.0),
         pd.Timedelta(hours=1), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 10.0),
        ("GBP30_SWEEP_RR3", "GBP", g_30, g_h1, gbp5, lambda ev, i, h, j, ts: _gbp_sweep(ev, i, h, j, ts, 48, True, 3.0, 8.0),
         pd.Timedelta(minutes=30), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 10.0),
        ("GBP30_PDBO_RR2", "GBP", g_30, g_h1, gbp5, _gbp_pd_breakout,
         pd.Timedelta(minutes=30), _sess_gbp(7, 20), _flat_gbp, 0.30, 0.6, (0.2, 0.5, 1.0), 10.0),
        ("US30_1H_SWEEP_RR3", "US30", u_h1, u_h1, ym5, lambda ev, i, h, j, ts: _us30_sweep(ev, i, h, j, ts, 48, 3.0),
         pd.Timedelta(hours=1), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0), 20.0),
        ("US30_30M_SWEEP_RR3", "US30", u_30, u_h1, ym5, lambda ev, i, h, j, ts: _us30_sweep(ev, i, h, j, ts, 48, 3.0),
         pd.Timedelta(minutes=30), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0), 20.0),
        ("US30_ORB15", "US30", u_15, u_h1, ym5, _us30_orb,
         pd.Timedelta(minutes=15), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0), 20.0),
        ("US30_1H_DONCH_RR2", "US30", u_h1, u_h1, ym5, _us30_donchian,
         pd.Timedelta(hours=1), _sess_us30, _flat_us30, 0.01, 5.0, (3.0, 6.0, 12.0), 20.0),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# GBP + US30 Strategy Search (user gates: GBP >=$10/mo @0.03 lot; US30 >=$20/mo @0.01 lot)",
        "",
        "Costs: GBP 0.2/0.5/1.0p spread + 0.6p commission, flat 20:25 UTC. US30 3/6/12pt + $5/lot, flat NY15:30.",
        "",
        "| Candidate | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | $/mo@targetlot |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, sym, ev, h1, raw5, fn, delta, sess, flat_fn, usd_factor, comm, spreads, _goal in specs:
        # GBP simulation runs in PRICE units: convert pip-based spread/commission first.
        sim_comm = comm * PIP if sym == "GBP" else comm
        sim_spreads = tuple(s * PIP for s in spreads) if sym == "GBP" else spreads
        trades, span_start, span_end = run_search(name, ev, h1, raw5, fn, delta, sess, flat_fn, 1.0, sim_comm, sim_spreads)
        _label = {v: k for k, v in zip(spreads, sim_spreads)}
        # convert net price units -> pips/points already in price units; normalize GBP to pips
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
    (outdir / "gbp_us30_search.json").write_text(json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8")
    (outdir / "gbp_us30_search.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
