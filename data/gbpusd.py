"""
Real-time GBP/USD ECN data fetcher for استراتژی زن خیانتکار.
Shares WebSocket candle and quote infrastructure from `data.eurusd`.
"""
from __future__ import annotations

import logging
from typing import Dict, Optional

import pandas as pd
import requests

from config import GBPUSD_DECIMALS, GBPUSD_PIP
from data.eurusd import (
    EURUSD_TV_SCANNER_URL,
    fetch_fx_tv_candles,
    fetch_fx_tv_ws_quote,
)

logger = logging.getLogger(__name__)

GBPUSD_TV_SYMBOLS = ("PEPPERSTONE:GBPUSD", "ICMARKETS:GBPUSD", "FX:GBPUSD", "OANDA:GBPUSD")
GBPUSD_SWISSQUOTE_URL = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/GBP/USD"


def get_gbpusd_1h(limit: int = 350) -> pd.DataFrame:
    """1-hour GBP/USD candles."""
    return fetch_fx_tv_candles(GBPUSD_TV_SYMBOLS, "1h", bars=limit, label="GBP/USD")


def get_gbpusd_15m(limit: int = 350) -> pd.DataFrame:
    """15-minute GBP/USD candles (Stage-2 day-pullback engine)."""
    return fetch_fx_tv_candles(GBPUSD_TV_SYMBOLS, "15m", bars=limit, label="GBP/USD")


def get_gbpusd_30m(limit: int = 350) -> pd.DataFrame:
    """30-minute GBP/USD candles (AI Price-Action snapshot)."""
    return fetch_fx_tv_candles(GBPUSD_TV_SYMBOLS, "30m", bars=limit, label="GBP/USD")


def get_gbpusd_5m(limit: int = 1500) -> pd.DataFrame:
    """5-minute GBP/USD candles for lifecycle evaluation."""
    return fetch_fx_tv_candles(GBPUSD_TV_SYMBOLS, "5m", bars=limit, label="GBP/USD")


def _get_gbpusd_swissquote_quote() -> Optional[Dict]:
    try:
        r = requests.get(GBPUSD_SWISSQUOTE_URL, timeout=5)
        r.raise_for_status()
        profiles = r.json()[0]["spreadProfilePrices"]
        best_p = min(profiles, key=lambda x: x["ask"] - x["bid"])
        mid = (float(best_p["bid"]) + float(best_p["ask"])) / 2.0
        bid = float(best_p["bid"])
        ask = float(best_p["ask"])
        return {
            "price": round(mid, GBPUSD_DECIMALS),
            "change_24h": 0.0,
            "bid": round(bid, GBPUSD_DECIMALS),
            "ask": round(ask, GBPUSD_DECIMALS),
            "spread_pips": round(max(0.0, ask - bid) / GBPUSD_PIP, 2),
            "source": "Swissquote GBP/USD",
        }
    except Exception as e:
        logger.warning(f"Swissquote GBP/USD quote failed: {e}")
    return None


def _get_gbpusd_scanner_quote() -> Optional[Dict]:
    try:
        r = requests.post(
            EURUSD_TV_SCANNER_URL,
            json={"symbols": {"tickers": list(GBPUSD_TV_SYMBOLS)}, "columns": ["close", "change"]},
            timeout=5,
        )
        r.raise_for_status()
        rows = r.json().get("data", [])
        by_sym = {row.get("s"): row.get("d") for row in rows if row.get("s") and row.get("d")}
        for sym in GBPUSD_TV_SYMBOLS:
            d = by_sym.get(sym)
            if d:
                return {
                    "price": round(float(d[0]), GBPUSD_DECIMALS),
                    "change_24h": round(float(d[1] or 0.0), 2),
                    "source": sym,
                }
    except Exception as e:
        logger.warning(f"TV Forex Scanner GBP/USD quote failed: {e}")
    return None


def get_gbpusd_price() -> dict:
    """Get real-time Spot GBP/USD ECN quote."""
    res = fetch_fx_tv_ws_quote(GBPUSD_TV_SYMBOLS, GBPUSD_DECIMALS, GBPUSD_PIP, label="GBP/USD")
    if res and res["price"] > 0:
        if res.get("bid") is not None and res.get("ask") is not None:
            return res
        # TV gave price but no Bid/Ask: borrow spread from Swissquote so the
        # risk guard can verify spread instead of blocking every entry.
        res_sq = _get_gbpusd_swissquote_quote()
        if res_sq and res_sq.get("bid") is not None and res_sq.get("ask") is not None:
            return {**res, "bid": res_sq["bid"], "ask": res_sq["ask"],
                    "spread_pips": res_sq.get("spread_pips")}
        return res  # risk_guard (blocking mode) will surface the missing quote

    res_tv = _get_gbpusd_scanner_quote()
    res_sq = _get_gbpusd_swissquote_quote()
    if res_sq and res_sq["price"] > 0:
        if res_tv:
            res_sq["change_24h"] = res_tv["change_24h"]
        return res_sq
    if res_tv and res_tv["price"] > 0:
        return res_tv

    raise RuntimeError("All real-time GBP/USD quote feeds failed.")
