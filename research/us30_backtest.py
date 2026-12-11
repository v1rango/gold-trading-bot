"""
US30 (Dow Jones) backtest importing indices_bot's OWN engine code read-only.

indices_bot is NOT modified. This script inserts that repo's root on sys.path
(before any trading_bot imports) and uses its strategies.indicators +
strategies.indices_engine (NY-session VWAP pullback engines for US30:
30M sl1.5/RR1.4 and 5M sl1.8/RR1.4; ORB is NAS100-only).

Data: mt5_data/YM_M5.csv.gz (CBOT mini-Dow futures proxy, 2023-05..2026-12).
Costs (assumptions, indices_bot has no commission config):
  spread scenarios 3/6/12 pts, commission $5/lot round-turn,
  fill at next 5m open +/- spread, SL-first intrabar,
  exit at NY 15:30 two trading days later if TP/SL not hit (swap ignored).
One open position at a time; engine's own 30m dedup via can_send_index_signal.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
INDICES_ROOT = REPO_ROOT.parent / "indices_bot"
sys.path.insert(0, str(INDICES_ROOT))

from config import NY_TZ  # indices_bot config (path priority)
from strategies.indicators import calculate_indicators  # indices_bot
from strategies.indices_engine import (  # indices_bot
    _check_index_vwap_pullback,
    can_send_index_signal,
    record_index_signal,
)

SPREAD_SCENARIOS = (3.0, 6.0, 12.0)
COMMISSION_PTS = 5.0  # $/lot round-turn, costs in points (1 lot = $1/pt assumption


def load_m5(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["timestamp_utc"])
    df = df.rename(columns={"timestamp_utc": "timestamp", "tick_volume": "volume"})
    df = df.set_index("timestamp").sort_index()
    df = df[~df.index.duplicated(keep="last")].dropna(subset=["open", "high", "low", "close"])
    return df[["open", "high", "low", "close", "volume"]]


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {"open": "first", "high": "max", "low": "min", "close": "last",
           "volume": "sum" if "volume" in df.columns else "count"}
    return df.resample(rule).agg(agg).dropna(subset=["open", "high", "low", "close"])


def _slice_with_tail(df: pd.DataFrame, pos: int, delta, lookback: int = 300) -> pd.DataFrame:
    seg = df.iloc[max(0, pos - lookback + 1):pos + 1].copy()
    ph = seg.iloc[[-1]].copy()
    ph.index = pd.DatetimeIndex([df.index[pos] + delta])
    return pd.concat([seg, ph])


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


def summarize(trades, start, end):
    months = max((end - start) / pd.Timedelta(days=30.44), 0.01)
    rs = [t["pnl_r"] for t in trades]
    eq = pk = mdd = 0.0
    streak = worst = 0
    for r in rs:
        eq += r; pk = max(pk, eq); mdd = max(mdd, pk - eq)
        streak = streak + 1 if r < 0 else 0
        worst = max(worst, streak)
    gp = sum(r for r in rs if r > 0); gl = abs(sum(r for r in rs if r < 0))
    return {
        "trades": len(rs), "trades_per_month": round(len(rs) / months, 2),
        "win_rate_pct": round(100 * sum(1 for r in rs if r > 0) / len(rs), 1) if rs else 0.0,
        "net_r": round(sum(rs), 2), "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
        "profit_factor": round(gp / gl, 2) if gl > 0 else None,
        "max_drawdown_r": round(mdd, 2), "max_loss_streak": worst,
        "net_pts_per_lot": round(sum(t["net_pts"] for t in trades), 1),
        "outcomes": {o: sum(1 for t in trades if t["outcome"] == o) for o in ("TP", "SL", "FLAT", "OPEN_END")},
    }


def period_report(trades, start, end):
    split = start + (end - start) * 0.6
    def subset(lo, hi):
        return [t for t in trades if lo <= pd.Timestamp(t["entry_time"]) < hi]
    return {"FULL": summarize(trades, start, end),
            "IS": summarize(subset(start, split), start, split),
            "OOS": summarize(subset(split, end + pd.Timedelta(seconds=1)), split, end),
            "split_at": str(split)}


def main() -> None:
    ap = argparse.ArgumentParser(description="US30 engine backtest (indices_bot code, read-only)")
    ap.add_argument("--ym-m5", default=str(REPO_ROOT / "mt5_data" / "YM_M5.csv.gz"))
    ap.add_argument("--outdir", default=str(REPO_ROOT / "research"))
    ap.add_argument("--hold-days", type=int, default=2, help="flat at NY15:30 this many days after entry (live tracker: no flat)")
    ap.add_argument("--allow-overlap", action="store_true", help="live-like: no one-position restriction (dedup cooldown only)")
    ap.add_argument("--tag", default="", help="output filename tag")
    args = ap.parse_args()

    raw5 = load_m5(Path(args.ym_m5))
    print(f"YM M5 bars={len(raw5)} {raw5.index[0]}..{raw5.index[-1]}")
    f1h = calculate_indicators(resample(raw5, "1h"))
    f30 = calculate_indicators(resample(raw5, "30min"))
    f5 = calculate_indicators(raw5.copy())
    idx5 = raw5.index

    state: dict = {"last_dir_utc": {}, "last_engine_bar": {}, "fired_sessions": []}
    trades: list[dict] = []
    busy_until = None
    h1_cache: dict = {}

    def h1_slice_at(t_eval):
        hpos = int(np.searchsorted(f1h.index.values, np.datetime64(t_eval - pd.Timedelta(hours=1)), side="right")) - 1
        if hpos < 205:
            return None, hpos
        if h1_cache.get("pos") != hpos:
            h1_cache["pos"] = hpos
            h1_cache["slice"] = _slice_with_tail(f1h, hpos, pd.Timedelta(hours=1), 260)
        return h1_cache["slice"], hpos

    n_eval = 0
    for pos in range(260, len(f5)):
        t_eval = f5.index[pos] + pd.Timedelta(minutes=5)
        ny = t_eval.tz_localize("UTC").tz_convert(NY_TZ)
        hm = ny.hour * 60 + ny.minute
        if ny.weekday() >= 5 or not (570 <= hm < 930):
            continue
        if not args.allow_overlap and busy_until is not None and t_eval <= busy_until:
            continue
        s1h, hpos = h1_slice_at(t_eval)
        if s1h is None:
            continue
        now_utc = t_eval.tz_localize("UTC").to_pydatetime()
        candidates = []
        # 30M engine only on 30M closes
        if t_eval.minute in (0, 30):
            p30 = int(np.searchsorted(f30.index.values, np.datetime64(t_eval - pd.Timedelta(minutes=30)), side="right")) - 1
            if p30 >= 35:
                s30 = _slice_with_tail(f30, p30, pd.Timedelta(minutes=30), 300)
                sig30 = _check_index_vwap_pullback(
                    s30, s1h, None, live_price=float(f30.iloc[p30]["close"]),
                    symbol_label="US30", decimals=1, tf_minutes=30, tf_label="30M",
                    strat_name="پولبک روند + VWAP (30M)", sl_mult=1.5, rr=1.4, adx_min=18.0,
                    sess_start_hm=570, sess_end_hm=930, touch_atr_mult=0.25,
                    require_4h=False, win_prob=57.0, now_utc=now_utc,
                )
                if sig30:
                    candidates.append(sig30)
        # 5M engine every 5m close
        s5 = _slice_with_tail(f5, pos, pd.Timedelta(minutes=5), 300)
        sig5 = _check_index_vwap_pullback(
            s5, s1h, None, live_price=float(f5.iloc[pos]["close"]),
            symbol_label="US30", decimals=1, tf_minutes=5, tf_label="5M",
            strat_name="پولبک روند + VWAP (5M)", sl_mult=1.8, rr=1.4, adx_min=20.0,
            sess_start_hm=570, sess_end_hm=930, touch_atr_mult=0.35,
            require_4h=False, win_prob=62.0, now_utc=now_utc,
        )
        if sig5:
            candidates.append(sig5)
        if not candidates:
            continue
        n_eval += 1
        sig = None
        for cand in candidates:
            ok, _ = can_send_index_signal(cand, state, now_utc=now_utc)
            if ok:
                sig = cand
                break
        if sig is None:
            continue
        record_index_signal(sig, state, now_utc=now_utc)
        fill_pos = int(np.searchsorted(idx5.values, np.datetime64(t_eval)))
        if fill_pos >= len(idx5):
            break
        fill_raw = float(raw5.iloc[fill_pos]["open"])
        # flat at NY 15:30 --hold-days later
        flat_ny_date = (ny + pd.Timedelta(days=args.hold_days)).date()
        deadline = pd.Timestamp(f"{flat_ny_date} 15:30").tz_localize(NY_TZ).tz_convert("UTC").tz_localize(None)
        end_pos = min(len(idx5), int(np.searchsorted(idx5.values, np.datetime64(deadline))) + 1)
        future = raw5.iloc[fill_pos:end_pos]
        if future.empty:
            continue
        busy_until = None
        for spread in SPREAD_SCENARIOS:
            entry_fill = fill_raw + spread if sig.direction == "BUY" else fill_raw
            risk = abs(entry_fill - sig.stop_loss)
            if risk <= 0:
                continue
            exit_ts, exit_px, outcome = _simulate(sig.direction, fill_raw, sig.stop_loss, sig.take_profit, spread, future, deadline)
            gross = (exit_px - entry_fill) if sig.direction == "BUY" else (entry_fill - exit_px)
            net = gross - COMMISSION_PTS
            trades.append({
                "candidate": sig.strategy_name, "spread_pts": spread,
                "entry_time": str(t_eval), "exit_time": str(exit_ts),
                "direction": sig.direction, "outcome": outcome,
                "net_pts": round(net, 1), "pnl_r": round(net / risk, 4),
                "risk_pts": round(risk, 1),
            })
            if spread == SPREAD_SCENARIOS[0]:
                busy_until = exit_ts

    start = f5.index[260] + pd.Timedelta(minutes=5)
    end = f5.index[-1] + pd.Timedelta(minutes=5)
    lines = [
        "# US30 Engine Backtest (indices_bot code, YM futures data)",
        "",
        f"- Data: YM M5 {raw5.index[0]} .. {raw5.index[-1]} ({len(raw5)} bars), resampled 5M/30M/1H",
        "- Engines: US30 30M VWAP pullback (SL1.5/RR1.4) + 5M VWAP pullback (SL1.8/RR1.4), NY 09:30-15:30; ORB is NAS100-only.",
        "- Costs (assumed, indices_bot has no commission config): spread 3/6/12 pts, commission $5/lot RT, SL-first, flat NY15:30 +2d.",
        f"- Scan evaluations with >=1 candidate: {n_eval}",
        "",
        "| Engine | Spread | Period | Trades | /Month | WR% | NetR | Exp.R | PF | MaxDD.R | LossStreak |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    report = {"candidates": {}}
    engines = sorted({t["candidate"] for t in trades}) + ["COMBINED"]
    for eng in engines:
        report["candidates"][eng] = {}
        for spread in SPREAD_SCENARIOS:
            subset = [t for t in trades if (eng == "COMBINED" or t["candidate"] == eng) and t["spread_pts"] == spread]
            rep = period_report(subset, start, end)
            report["candidates"][eng][str(spread)] = rep
            for period in ("FULL", "IS", "OOS"):
                s = rep[period]
                pf = s["profit_factor"] if s["profit_factor"] is not None else "inf"
                lines.append(
                    f"| {eng} | {spread} | {period} | {s['trades']} | {s['trades_per_month']} | {s['win_rate_pct']} | "
                    f"{s['net_r']:+.2f} | {s['expectancy_r']:+.3f} | {pf} | {s['max_drawdown_r']} | {s['max_loss_streak']} |"
                )
    lines.append("")
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    _tag = f"_{args.tag}" if args.tag else ""
    (outdir / f"us30_backtest{_tag}.json").write_text(json.dumps({"report": report, "trades": trades}, indent=2), encoding="utf-8")
    (outdir / f"us30_backtest{_tag}.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
