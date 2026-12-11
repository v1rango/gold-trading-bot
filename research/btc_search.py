"""
BTC/USD strategy search (round A) — Trendo-simulated costs.

Trendo BTCUSD specs (user screenshot / indices_bot config):
  contract 1 BTC/lot, tick value $1 per $1 move per lot, stop level $10,
  swap -$25/lot/night -> flat by 21:00 UTC same day (pre-rollover),
  spread guard $15 (normal ~$5), commission assumed $10/lot round-turn.
At 0.01 lot: $0.01 per $1 price move; $15/month target = +1500 net $ points/month.

Acceptance gate (user): >=10 trades/month AND >=$15/month net at 0.01 lot
(FULL), profitable OOS at stressed $10 spread. ALL candidates reported.

Candidates return (direction, sl_dist_usd, tp_price) — TP may be structural
(range midpoint / VWAP / band middle) so RR can exceed 2-3 when structure allows.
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
from strategies.backtester import resample_ohlcv  # noqa: E402
from strategies.indicators import calculate_indicators  # noqa: E402

COMMISSION_USD = 10.0          # per 1.0 lot round-turn
SPREAD_SCENARIOS = (5.0, 10.0, 20.0)  # $ normal / stressed / severe
FLAT_UTC_HOUR = 21


def _prep(df: pd.DataFrame) -> pd.DataFrame:
    out = calculate_indicators(df)
    out["vol_sma20"] = out["volume"].rolling(20).mean()
    return out


def _htf_btc(h1: pd.DataFrame, j: int):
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


def _sweep_1h(ev, i, h1, j, rr_mode):
    if i < 60:
        return None
    r = ev.iloc[i]
    cols = ("atr", "adx", "rsi", "vol_sma20")
    if any(pd.isna(r[c]) for c in cols):
        return None
    if float(r["adx"]) > 35 or float(r["atr"]) / float(r["close"]) < 0.0015:
        return None
    if float(r["vol_sma20"]) <= 0 or float(r["volume"]) < 1.10 * float(r["vol_sma20"]):
        return None
    prev = ev.iloc[i - 48:i]
    prev_hi, prev_lo = float(prev["high"].max()), float(prev["low"].min())
    close, open_ = float(r["close"]), float(r["open"])
    sl_dist = max(10.0, 1.2 * float(r["atr"]))
    mid = (prev_hi + prev_lo) / 2
    if float(r["high"]) > prev_hi and close < prev_hi and close < open_ and float(r["rsi"]) > 55:
        if rr_mode == "mid":
            if (close - mid) < 1.5 * sl_dist:
                return None
            tp = mid
        else:
            tp = close - rr_mode * sl_dist
        return "SELL", sl_dist, tp
    if float(r["low"]) < prev_lo and close > prev_lo and close > open_ and float(r["rsi"]) < 45:
        if rr_mode == "mid":
            if (mid - close) < 1.5 * sl_dist:
                return None
            tp = mid
        else:
            tp = close + rr_mode * sl_dist
        return "BUY", sl_dist, tp
    return None


def _vwap_fade_30(ev, i, h1, j):
    if i < 2:
        return None
    r = ev.iloc[i]
    if any(pd.isna(r[c]) for c in ("atr", "vwap")):
        return None
    atr, close, vwap = float(r["atr"]), float(r["close"]), float(r["vwap"])
    rng = float(r["high"]) - float(r["low"])
    if rng <= 0:
        return None
    if close > vwap + 2 * atr and close < float(r["open"]) and (float(r["high"]) - close) >= 0.5 * rng:
        sl = float(r["high"]) + 25.0
        risk = sl - close
        if risk <= 0 or risk > 600 or (close - vwap) < 1.3 * risk:
            return None
        return "SELL", risk, vwap
    if close < vwap - 2 * atr and close > float(r["open"]) and (close - float(r["low"])) >= 0.5 * rng:
        sl = float(r["low"]) - 25.0
        risk = close - sl
        if risk <= 0 or risk > 600 or (vwap - close) < 1.3 * risk:
            return None
        return "BUY", risk, vwap
    return None


def _donchian_1h(ev, i, h1, j):
    if i < 25:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    if any(pd.isna(r[c]) for c in ("atr", "adx")) or float(r["adx"]) < 22:
        return None
    win = ev.iloc[i - 20:i]
    rh, rl = float(win["high"].max()), float(win["low"].min())
    sl_dist = max(10.0, 1.5 * float(r["atr"]))
    if float(p["close"]) <= rh and float(r["close"]) > rh and float(r["close"]) > float(r["open"]):
        return "BUY", sl_dist, float(r["close"]) + 2.0 * sl_dist
    if float(p["close"]) >= rl and float(r["close"]) < rl and float(r["close"]) < float(r["open"]):
        return "SELL", sl_dist, float(r["close"]) - 2.0 * sl_dist
    return None


def _pb30_rr2(ev, i, h1, j):
    d = _htf_btc(h1, j)
    if d is None or i < 2:
        return None
    r, p = ev.iloc[i], ev.iloc[i - 1]
    cols = ("atr", "adx", "ema_20", "vwap", "rsi", "rsi_7", "osc_k", "osc_d")
    if any(pd.isna(r[c]) or pd.isna(p[c]) for c in cols) or float(r["adx"]) < 18:
        return None
    atr = float(r["atr"])
    sl_dist = max(1.5 * atr, 80.0)
    if sl_dist > 700:
        return None
    if d == "BUY" and float(r["close"]) > float(r["open"]) and float(r["rsi"]) < 65:
        if min(float(r["low"]), float(p["low"])) <= float(r["ema_20"]) + 0.2 * atr \
                and float(r["close"]) > float(r["vwap"]) \
                and ((p["osc_k"] <= p["osc_d"] and r["osc_k"] > r["osc_d"]) or (float(p["rsi_7"]) < 40 and float(r["rsi_7"]) > float(p["rsi_7"]))):
            return "BUY", sl_dist, float(r["close"]) + 2.0 * sl_dist
    if d == "SELL" and float(r["close"]) < float(r["open"]) and float(r["rsi"]) > 35:
        if max(float(r["high"]), float(p["high"])) >= float(r["ema_20"]) - 0.2 * atr \
                and float(r["close"]) < float(r["vwap"]) \
                and ((p["osc_k"] >= p["osc_d"] and r["osc_k"] < r["osc_d"]) or (float(p["rsi_7"]) > 60 and float(r["rsi_7"]) < float(p["rsi_7"]))):
            return "SELL", sl_dist, float(r["close"]) - 2.0 * sl_dist
    return None


def _impulse_fade_15(ev, i, h1, j):
    if i < 10:
        return None
    r = ev.iloc[i]
    if pd.isna(r["atr"]):
        return None
    for e in range(i - 1, i - 5, -1):
        if e < 4:
            continue
        atr_e = float(ev.iloc[e]["atr"])
        if pd.isna(atr_e) or atr_e <= 0:
            continue
        move = float(ev.iloc[e]["close"]) - float(ev.iloc[e - 4]["close"])
        if abs(move) < 2.5 * atr_e:
            continue
        up = move > 0
        extreme = float(ev.iloc[e]["high"]) if up else float(ev.iloc[e]["low"])
        seg = ev.iloc[e + 1:i + 1]
        if seg.empty or (float(seg["high"].max()) - float(seg["low"].min())) > 1.2 * atr_e:
            continue
        target = (float(ev.iloc[e]["close"]) + float(ev.iloc[e - 4]["close"])) / 2
        if up:
            if float(seg["close"].max()) > extreme + 5:
                continue
            if not (float(r["close"]) < float(r["open"]) and float(r["close"]) < float(ev.iloc[i - 1]["close"])):
                continue
            sl = extreme + 20.0
            risk = sl - float(r["close"])
            reward = float(r["close"]) - target
            if risk <= 0 or risk > 600 or reward < 1.0 * risk:
                continue
            return "SELL", risk, target
        else:
            if float(seg["close"].min()) < extreme - 5:
                continue
            if not (float(r["close"]) > float(r["open"]) and float(r["close"]) > float(ev.iloc[i - 1]["close"])):
                continue
            sl = extreme - 20.0
            risk = float(r["close"]) - sl
            reward = target - float(r["close"])
            if risk <= 0 or risk > 600 or reward < 1.0 * risk:
                continue
            return "BUY", risk, target
    return None


def _bb_fade_30(ev, i, h1, j):
    if i < 2:
        return None
    r = ev.iloc[i]
    cols = ("atr", "adx", "bb_upper", "bb_lower", "bb_middle")
    if any(pd.isna(r[c]) for c in cols) or float(r["adx"]) >= 25:
        return None
    close = float(r["close"])
    if close > float(r["bb_upper"]) and close < float(r["open"]):
        sl = float(r["high"]) + 20.0
        risk = sl - close
        reward = close - float(r["bb_middle"])
        if risk <= 0 or risk > 600 or reward < 1.3 * risk:
            return None
        return "SELL", risk, float(r["bb_middle"])
    if close < float(r["bb_lower"]) and close > float(r["open"]):
        sl = float(r["low"]) - 20.0
        risk = close - sl
        reward = float(r["bb_middle"]) - close
        if risk <= 0 or risk > 600 or reward < 1.3 * risk:
            return None
        return "BUY", risk, float(r["bb_middle"])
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


def _first_idx(index, ts):
    return int(np.searchsorted(index.values, np.datetime64(ts)))


def run_candidate(name, ev, h1, df5_raw, fn, delta, win_start, win_end, cooldown_min=60):
    idx5 = df5_raw.index
    h1_vals = h1.index.values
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
        j = int(np.searchsorted(h1_vals, np.datetime64(t_eval - pd.Timedelta(hours=1)), side="right")) - 1
        if j < 205:
            continue
        res = fn(ev, pos, h1, j)
        if res is None:
            continue
        direction, sl_dist, tp_price = res
        last = last_by_dir.get(direction)
        if last is not None and (t_eval - last) < pd.Timedelta(minutes=cooldown_min):
            continue
        close_px = float(ev.iloc[pos]["close"])
        sl_price = close_px - sl_dist if direction == "BUY" else close_px + sl_dist
        # structural TP sanity
        if direction == "BUY" and tp_price <= close_px:
            continue
        if direction == "SELL" and tp_price >= close_px:
            continue
        fill_pos = _first_idx(idx5, t_eval)
        if fill_pos >= len(idx5):
            break
        fill_raw = float(df5_raw.iloc[fill_pos]["open"])
        deadline = pd.Timestamp(t_eval.date()).replace(hour=FLAT_UTC_HOUR)
        end_pos = min(len(idx5), _first_idx(idx5, deadline) + 1)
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
            net = gross - COMMISSION_USD
            trades.append({
                "candidate": name, "spread_usd": spread,
                "entry_time": str(t_eval), "exit_time": str(exit_ts),
                "direction": direction, "outcome": outcome,
                "net_usd_points": round(net, 2),  # per 1.0 lot; x0.01 for 0.01 lot
                "pnl_r": round(net / risk, 4),
                "risk_usd": round(risk, 2),
                "rr": round(abs(tp_price - close_px) / sl_dist, 2) if sl_dist else 0,
            })
            if spread == SPREAD_SCENARIOS[0]:
                busy_until = exit_ts
    return trades, ev.index[warmup] + delta, ev.index[-1] + delta


def summarize(trades, start, end):
    months = max((end - start) / pd.Timedelta(days=30.44), 0.01)
    rs = [t["pnl_r"] for t in trades]
    equity = peak = max_dd = 0.0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    gp = sum(r for r in rs if r > 0)
    gl = abs(sum(r for r in rs if r < 0))
    net_points = sum(t["net_usd_points"] for t in trades)
    return {
        "trades": len(rs),
        "trades_per_month": round(len(rs) / months, 2),
        "win_rate_pct": round(100.0 * sum(1 for r in rs if r > 0) / len(rs), 1) if rs else 0.0,
        "net_r": round(sum(rs), 2),
        "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
        "profit_factor": round(gp / gl, 2) if gl > 0 else None,
        "max_drawdown_r": round(max_dd, 2),
        "net_usd_0.01_lot_total": round(net_points * 0.01, 2),
        "net_usd_0.01_lot_per_month": round(net_points * 0.01 / months, 2),
        "outcomes": {o: sum(1 for t in trades if t["outcome"] == o) for o in ("TP", "SL", "FLAT", "OPEN_END")},
    }


def period_report(trades, start, end):
    split = start + (end - start) * 0.6
    def subset(lo, hi):
        return [t for t in trades if lo <= pd.Timestamp(t["entry_time"]) < hi]
    return {
        "FULL": summarize(trades, start, end),
        "IS": summarize(subset(start, split), start, split),
        "OOS": summarize(subset(split, end + pd.Timedelta(seconds=1)), split, end),
        "split_at": str(split),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="BTC strategy search round A")
    ap.add_argument("--btc-m5", default=str(REPO_ROOT / "mt5_data" / "BTCUSD_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    args = ap.parse_args()

    raw5 = load_m5(Path(args.btc_m5))
    print(f"BTC M5 bars={len(raw5)} {raw5.index[0]}..{raw5.index[-1]}")
    f1h = _prep(resample_ohlcv(raw5, "1h"))
    f30 = _prep(resample_ohlcv(raw5, "30min"))
    f15 = _prep(resample_ohlcv(raw5, "15min"))

    specs = [
        ("BTC1H_SWEEP_RR115", f1h, f1h, lambda ev, i, h, j: _sweep_1h(ev, i, h, j, 1.15), pd.Timedelta(hours=1), 7, 21),
        ("BTC1H_SWEEP_MID", f1h, f1h, lambda ev, i, h, j: _sweep_1h(ev, i, h, j, "mid"), pd.Timedelta(hours=1), 7, 21),
        ("BTC1H_SWEEP_RR3", f1h, f1h, lambda ev, i, h, j: _sweep_1h(ev, i, h, j, 3.0), pd.Timedelta(hours=1), 7, 21),
        ("BTC30_VWAP_FADE", f30, f1h, _vwap_fade_30, pd.Timedelta(minutes=30), 6, 21),
        ("BTC1H_DONCH_RR2", f1h, f1h, _donchian_1h, pd.Timedelta(hours=1), 6, 21),
        ("BTC30_PB_RR2", f30, f1h, _pb30_rr2, pd.Timedelta(minutes=30), 6, 21),
        ("BTC15_IMPF", f15, f1h, _impulse_fade_15, pd.Timedelta(minutes=15), 6, 21),
        ("BTC30_BB_FADE", f30, f1h, _bb_fade_30, pd.Timedelta(minutes=30), 6, 21),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# BTC Strategy Search — Round A (Trendo-Simulated)",
        "",
        "Costs: commission $10/lot RT, spread $5/$10/$20 scenarios, flat 21:00 UTC, next-5m-open fill, SL-first.",
        "Gate (user): >=10 trades/month AND >=$15/month net at 0.01 lot (FULL), OOS profitable at $10 spread.",
        "",
        "| Candidate | Spread$ | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | $/mo@0.01 |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, ev, h1, fn, delta, ws, we in specs:
        trades, span_start, span_end = run_candidate(name, ev, h1, raw5, fn, delta, ws, we)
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
    (outdir / "btc_search_a.json").write_text(json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8")
    (outdir / "btc_search_a.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
