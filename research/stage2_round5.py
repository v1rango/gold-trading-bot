"""
Stage-2 round 5: previously untested families.

  EUR30_BORT / GBP30_BORT : London-range (07:00-09:30 UTC) breakout + retest of
                            the broken edge within 3h, H1-trend aligned.
                            SL below retest-bar low (buffer), RR 1.5, risk<=30p.
  EUR15_SMC  / GBP15_SMC  : Asia-range liquidity sweep + displacement/CHoCH +
                            FVG retracement entry (15M). SL beyond sweep extreme,
                            RR 1.5, risk caps 25p (EUR) / 35p (GBP).
  EUR30_DIV  / GBP30_DIV  : RSI divergence vs 15-bar swing extreme in low-ADX
                            regime, fade to VWAP (variable RR, >=1.2 required).

Same Trendo simulation/protocol as rounds 1-4. ALL results reported.
Gate: FULL+IS+OOS PF>1 at stressed 0.5p spread to be considered for live.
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
from stage2_candidates import _htf_eur_loose, _htf_gbp  # noqa: E402
from stage2_round2 import run_candidate  # noqa: E402
from strategies.backtester import resample_ohlcv  # noqa: E402
from strategies.indicators import calculate_indicators  # noqa: E402


def _day_range(ev: pd.DataFrame, bar_ts, start_hour: int, end_hour: int):
    day_start = pd.Timestamp(bar_ts.date()).replace(hour=start_hour)
    lo = int(np.searchsorted(ev.index.values, np.datetime64(day_start)))
    hi = int(np.searchsorted(ev.index.values, np.datetime64(day_start + pd.Timedelta(hours=end_hour - start_hour))))
    if hi - lo < 3:
        return None
    seg = ev.iloc[lo:hi]
    return float(seg["high"].max()), float(seg["low"].min())


def _bort(ev, i, h1, j, ts, oj, htf_fn, buf_pips):
    d = htf_fn(h1, j)
    if d is None or i < 8:
        return None
    rng = _day_range(ev, ts, 7, 9)
    if rng is None:
        return None
    rh, rl = rng
    if not (8.0 <= (rh - rl) / PIP <= 50.0):
        return None
    r = ev.iloc[i]
    # find breakout bar within previous 6 bars (close beyond edge, prev close inside)
    for bpos in range(i - 1, max(i - 6, 1) - 1, -1):
        b, pb = ev.iloc[bpos], ev.iloc[bpos - 1]
        if d == "BUY":
            broke = pb["close"] <= rh and b["close"] > rh + PIP
            retest = r["low"] <= rh + 2 * PIP and r["close"] > rh and r["close"] > r["open"]
        else:
            broke = pb["close"] >= rl and b["close"] < rl - PIP
            retest = r["high"] >= rl - 2 * PIP and r["close"] < rl and r["close"] < r["open"]
        if broke and retest:
            if any(pd.isna(r[c]) for c in ("atr",)):
                return None
            if d == "BUY":
                sl_px = float(r["low"]) - buf_pips * PIP
                risk = (float(r["close"]) - sl_px) / PIP
            else:
                sl_px = float(r["high"]) + buf_pips * PIP
                risk = (sl_px - float(r["close"])) / PIP
            if risk <= 0 or risk > 30.0:
                return None
            return d, risk, 1.5, f"{ts.date()}:BORT"
    return None


def _smc(ev, i, h1, j, ts, oj, buf_pips, max_risk):
    if i < 40:
        return None
    rng = _day_range(ev, ts, 0, 7)
    if rng is None:
        return None
    ah, al = rng
    if not (8.0 <= (ah - al) / PIP <= 60.0):
        return None
    r = ev.iloc[i]
    # displacement bar within previous 4 bars, with 3-candle FVG + prior sweep
    for dpos in range(i - 1, max(i - 4, 2) - 1, -1):
        dbar, pbar = ev.iloc[dpos], ev.iloc[dpos - 1]
        body = abs(float(dbar["close"]) - float(dbar["open"]))
        bar_rng = float(dbar["high"]) - float(dbar["low"])
        if bar_rng <= 0 or body / bar_rng < 0.6:
            continue
        # BUY: sell-side raid (close below Asia low) in 3 bars before displacement,
        # bullish displacement + bullish FVG (low[d] > high[d-2]), retrace to FVG mid.
        raid_bars_buy = ev.iloc[max(dpos - 3, 0):dpos]
        raid_low = float(raid_bars_buy["low"].min()) if len(raid_bars_buy) else None
        swept_buy = raid_low is not None and bool(((raid_bars_buy["low"] < al) & (raid_bars_buy["close"] < al)).any())
        fvg_buy = float(dbar["low"]) > float(ev.iloc[dpos - 2]["high"])
        if swept_buy and fvg_buy and float(dbar["close"]) > float(pbar["high"]) and float(dbar["close"]) > float(dbar["open"]):
            mid = (float(ev.iloc[dpos - 2]["high"]) + float(dbar["low"])) / 2
            if float(r["low"]) <= mid and float(r["close"]) >= mid and float(r["close"]) > float(r["open"]):
                sl_px = raid_low - buf_pips * PIP
                risk = (float(r["close"]) - sl_px) / PIP
                if 0 < risk <= max_risk:
                    return "BUY", risk, 1.5, f"{ts.date()}:SMCUP"
        # SELL mirror
        raid_bars_sell = ev.iloc[max(dpos - 3, 0):dpos]
        raid_high = float(raid_bars_sell["high"].max()) if len(raid_bars_sell) else None
        swept_sell = raid_high is not None and bool(((raid_bars_sell["high"] > ah) & (raid_bars_sell["close"] > ah)).any())
        fvg_sell = float(dbar["high"]) < float(ev.iloc[dpos - 2]["low"])
        if swept_sell and fvg_sell and float(dbar["close"]) < float(pbar["low"]) and float(dbar["close"]) < float(dbar["open"]):
            mid = (float(ev.iloc[dpos - 2]["low"]) + float(dbar["high"])) / 2
            if float(r["high"]) >= mid and float(r["close"]) <= mid and float(r["close"]) < float(r["open"]):
                sl_px = raid_high + buf_pips * PIP
                risk = (sl_px - float(r["close"])) / PIP
                if 0 < risk <= max_risk:
                    return "SELL", risk, 1.5, f"{ts.date()}:SMCDN"
    return None


def _divergence(ev, i, h1, j, ts, oj, buf_pips):
    if i < 20:
        return None
    r = ev.iloc[i]
    if any(pd.isna(r[c]) for c in ("atr", "adx", "vwap", "rsi")) or float(r["adx"]) >= 20:
        return None
    look = ev.iloc[i - 15:i]
    atr = float(r["atr"])
    # SELL fade: new 15-bar high with lower RSI + rejection close, extended above VWAP
    hpos_rel = int(look["high"].values.argmax())
    prior_high = float(look.iloc[hpos_rel]["high"])
    prior_rsi_high = float(look.iloc[hpos_rel]["rsi"])
    if (
        float(r["high"]) > prior_high and float(r["rsi"]) < prior_rsi_high
        and float(r["close"]) > float(r["vwap"]) + 1.0 * atr and float(r["close"]) < float(r["high"])
    ):
        sl_px = float(r["high"]) + buf_pips * PIP
        risk = (sl_px - float(r["close"])) / PIP
        reward = (float(r["close"]) - float(r["vwap"])) / PIP
        if 0 < risk <= 25.0 and reward >= 1.2 * risk:
            return "SELL", risk, reward / risk, None
    # BUY fade mirror
    lpos_rel = int(look["low"].values.argmin())
    prior_low = float(look.iloc[lpos_rel]["low"])
    prior_rsi_low = float(look.iloc[lpos_rel]["rsi"])
    if (
        float(r["low"]) < prior_low and float(r["rsi"]) > prior_rsi_low
        and float(r["close"]) < float(r["vwap"]) - 1.0 * atr and float(r["close"]) > float(r["low"])
    ):
        sl_px = float(r["low"]) - buf_pips * PIP
        risk = (float(r["close"]) - sl_px) / PIP
        reward = (float(r["vwap"]) - float(r["close"])) / PIP
        if 0 < risk <= 25.0 and reward >= 1.2 * risk:
            return "BUY", risk, reward / risk, None
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage-2 round-5 candidate backtests")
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
        ("EUR30_BORT", "EUR/USD", eur_30, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _bort(ev, i, h, j, ts, oj, _htf_eur_loose, 5.0),
         pd.Timedelta(minutes=30), 9, 15, 45),
        ("GBP30_BORT", "GBP/USD", gbp_30, gbp_h1, gbp5,
         lambda ev, i, h, j, ts, oj: _bort(ev, i, h, j, ts, oj, _htf_gbp, 8.0),
         pd.Timedelta(minutes=30), 9, 15, 60),
        ("EUR15_SMC", "EUR/USD", eur_15, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _smc(ev, i, h, j, ts, oj, 5.0, 25.0),
         pd.Timedelta(minutes=15), 7, 16, 45),
        ("GBP15_SMC", "GBP/USD", gbp_15, gbp_h1, gbp5,
         lambda ev, i, h, j, ts, oj: _smc(ev, i, h, j, ts, oj, 8.0, 35.0),
         pd.Timedelta(minutes=15), 7, 17, 60),
        ("EUR30_DIV", "EUR/USD", eur_30, eur_h1, eur5,
         lambda ev, i, h, j, ts, oj: _divergence(ev, i, h, j, ts, oj, 5.0),
         pd.Timedelta(minutes=30), 7, 16, 45),
        ("GBP30_DIV", "GBP/USD", gbp_30, gbp_h1, gbp5,
         lambda ev, i, h, j, ts, oj: _divergence(ev, i, h, j, ts, oj, 8.0),
         pd.Timedelta(minutes=30), 7, 17, 60),
    ]

    all_trades: list[dict] = []
    report: dict = {"candidates": {}}
    lines = [
        "# Stage-2 Round-5 Candidate Backtests (Trendo-Simulated)",
        "",
        "Previously untested families: breakout-retest, SMC sweep+FVG, RSI-divergence fade to VWAP.",
        "Same costs/protocol as rounds 1-4. ALL reported.",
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
    (outdir / "stage2_round5.json").write_text(
        json.dumps({"report": report, "trades": all_trades}, indent=2), encoding="utf-8"
    )
    (outdir / "stage2_round5.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
