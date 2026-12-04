"""
CLI Backtester for XAU/USD strategies (does not affect live scanning or state.json).
Usage:
  python backtest.py --bars 2000
  python backtest.py --csv path/to/xauusd_5m.csv --be-at-1r
"""
from __future__ import annotations

import argparse
import pandas as pd

from config import EURUSD_COMMISSION_PIPS, EURUSD_PIP
from data.eurusd import (
    get_eurusd_15m,
    get_eurusd_1h,
    get_eurusd_30m,
    get_eurusd_4h,
    get_eurusd_5m,
)
from data.gold import get_gold_5m, get_gold_15m, get_gold_30m, get_gold_1h, get_gold_4h
from strategies.backtester import format_backtest_report, run_backtest


def main() -> None:
    parser = argparse.ArgumentParser(description="Strategy Backtester (EUR/USD & XAU/USD)")
    parser.add_argument("--symbol", type=str, default="EURUSD", choices=["EURUSD", "XAUUSD"], help="Instrument to backtest (default EURUSD)")
    parser.add_argument("--csv", type=str, default="", help="Optional CSV with timestamp,open,high,low,close[,volume]")
    parser.add_argument("--bars", type=int, default=5000, help="Bars to fetch from TradingView when --csv is omitted")
    parser.add_argument("--spread", type=float, default=None, help="Assumed raw spread in price units (default 0.00002 for Trendo EURUSD, 0.40 for XAUUSD)")
    parser.add_argument("--commission", type=float, default=None, help="Round-turn commission in price units (default 0.00006 = $6/lot for Trendo EURUSD, 0 for XAUUSD)")
    parser.add_argument("--be-at-1r", action="store_true", help="Simulate moving SL to breakeven at +1R")
    parser.add_argument("--all-hours", action="store_true", help="Test 24h instead of session window")
    args = parser.parse_args()

    is_fx = args.symbol.upper() == "EURUSD"
    spread = args.spread if args.spread is not None else (0.2 * EURUSD_PIP if is_fx else 0.40)
    commission = args.commission if args.commission is not None else (EURUSD_COMMISSION_PIPS * EURUSD_PIP if is_fx else 0.0)
    hours_tehran = None if (args.all_hours or is_fx) else (10, 24)
    hours_utc = None if args.all_hours else ((7, 16) if is_fx else None)
    flat_utc = 19 if is_fx else None

    if args.csv:
        df5m = pd.read_csv(args.csv)
        ts_col = "timestamp" if "timestamp" in df5m.columns else df5m.columns[0]
        df5m[ts_col] = pd.to_datetime(df5m[ts_col])
        df5m = df5m.set_index(ts_col).sort_index()
        report = run_backtest(
            df5m=df5m,
            active_hours_tehran=hours_tehran,
            active_hours_utc=hours_utc,
            spread_points=spread,
            commission_points=commission,
            move_to_be_at_1r=args.be_at_1r,
            symbol=args.symbol,
            flat_hour_utc=flat_utc,
        )
    else:
        print(f"Fetching live historical {args.symbol} bars (up to {args.bars}) from TradingView...")
        if is_fx:
            df5m = get_eurusd_5m(limit=args.bars)
            df15m = get_eurusd_15m(limit=min(args.bars, 4000))
            df30m = get_eurusd_30m(limit=min(args.bars, 3000))
            df1h = get_eurusd_1h(limit=1500)
            df4h = get_eurusd_4h(limit=400)
        else:
            df5m = get_gold_5m(limit=args.bars)
            df15m = get_gold_15m(limit=args.bars)
            df30m = get_gold_30m(limit=args.bars)
            df1h = get_gold_1h(limit=max(args.bars, 400))
            df4h = get_gold_4h(limit=400)
        report = run_backtest(
            df5m=df5m,
            df15m=df15m,
            df30m=df30m,
            df1h=df1h,
            df4h=df4h,
            active_hours_tehran=hours_tehran,
            active_hours_utc=hours_utc,
            spread_points=spread,
            commission_points=commission,
            move_to_be_at_1r=args.be_at_1r,
            symbol=args.symbol,
            flat_hour_utc=flat_utc,
        )

    print(format_backtest_report(report, unit="pips" if is_fx else "$"))


if __name__ == "__main__":
    main()
