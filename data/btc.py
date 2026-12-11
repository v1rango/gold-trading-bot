"""
BTC/USD candle & quote fetcher for the AI Price-Action test engine.

Modeled on indices_bot/data/btc.py (read-only reference, that repo is untouched):
Primary TradingView WebSocket (BINANCE:BTCUSDT / COINBASE:BTCUSD / BYBIT:BTCUSDT),
Fallback Binance public REST API.
"""
from __future__ import annotations

import logging
from typing import Dict, Optional

import pandas as pd
import requests

from config import BTC_DECIMALS
from data.eurusd import fetch_fx_tv_candles, fetch_fx_tv_ws_quote

logger = logging.getLogger(__name__)

BTC_TV_SYMBOLS = ("BINANCE:BTCUSDT", "COINBASE:BTCUSD", "BYBIT:BTCUSDT", "BITSTAMP:BTCUSD")
_BINANCE_KLINES_URL = "https://api.binance.com/api/v3/klines"
_BINANCE_BOOK_URL = "https://api.binance.com/api/v3/ticker/bookTicker"
_BINANCE_24H_URL = "https://api.binance.com/api/v3/ticker/24hr"
_BINANCE_INTERVAL_MAP = {"5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "4h": "4h"}


def _fetch_binance_rest_candles(interval: str, limit: int = 350) -> Optional[pd.DataFrame]:
    tf = _BINANCE_INTERVAL_MAP.get(interval, "30m")
    try:
        r = requests.get(
            _BINANCE_KLINES_URL,
            params={"symbol": "BTCUSDT", "interval": tf, "limit": min(max(limit, 50), 1000)},
            timeout=8,
        )
        r.raise_for_status()
        rows = r.json()
        if not rows or len(rows) < 50:
            return None
        parsed = [
            {
                "timestamp": pd.to_datetime(int(it[0]), unit="ms"),
                "open": float(it[1]),
                "high": float(it[2]),
                "low": float(it[3]),
                "close": float(it[4]),
                "volume": float(it[5]),
            }
            for it in rows
        ]
        df = pd.DataFrame(parsed).set_index("timestamp").sort_index()
        df = df[~df.index.duplicated(keep="last")].dropna()
        logger.info(f"Fetched {len(df)} BTCUSD candles ({interval}) from Binance REST")
        return df.tail(limit)
    except Exception as e:
        logger.warning(f"Binance REST BTCUSD candles failed ({interval}): {e}")
        return None


def get_btc_candles(interval: str = "30m", limit: int = 350) -> pd.DataFrame:
    """Fetch BTCUSD OHLCV candles (TV WS primary, Binance REST fallback)."""
    try:
        return fetch_fx_tv_candles(BTC_TV_SYMBOLS, interval, bars=limit, label="BTC/USD")
    except Exception as tv_err:
        logger.warning(f"TV WS BTC/USD candle fetch failed, trying Binance REST: {tv_err}")
        df_rest = _fetch_binance_rest_candles(interval, limit=limit)
        if df_rest is not None and not df_rest.empty:
            return df_rest
        raise RuntimeError(f"All BTC/USD candle feeds failed ({interval}): {tv_err}")


def _get_binance_rest_quote() -> Optional[Dict]:
    try:
        book = requests.get(_BINANCE_BOOK_URL, params={"symbol": "BTCUSDT"}, timeout=5).json()
        bid = float(book["bidPrice"])
        ask = float(book["askPrice"])
        mid = (bid + ask) / 2.0
        chp = 0.0
        try:
            t24 = requests.get(_BINANCE_24H_URL, params={"symbol": "BTCUSDT"}, timeout=5).json()
            chp = float(t24.get("priceChangePercent", 0.0) or 0.0)
        except Exception:
            pass
        return {
            "price": round(mid, BTC_DECIMALS),
            "change_24h": round(chp, 2),
            "bid": round(bid, BTC_DECIMALS),
            "ask": round(ask, BTC_DECIMALS),
            "source": "BINANCE:BTCUSDT (REST)",
        }
    except Exception as e:
        logger.warning(f"Binance REST BTC/USD quote failed: {e}")
        return None


def get_btc_price() -> dict:
    """Fetch real-time BTC/USD Bid/Ask quote."""
    res = fetch_fx_tv_ws_quote(BTC_TV_SYMBOLS, BTC_DECIMALS, 1.0, label="BTC/USD")
    if res and res.get("price", 0) > 0:
        return res
    res_rest = _get_binance_rest_quote()
    if res_rest and res_rest.get("price", 0) > 0:
        return res_rest
    raise RuntimeError("All real-time BTC/USD quote feeds failed.")
