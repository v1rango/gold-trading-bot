"""
Real-time EUR/USD data fetcher calibrated to Trendo ECN (raw spread + $6/lot).
Primary:  TradingView WebSocket (PEPPERSTONE:EURUSD, ICMARKETS:EURUSD, fallback FX:EURUSD / OANDA:EURUSD)
          -> Zero delay, ECN Spot EUR/USD OHLCV candles with tick volume matching Trendo prices.
Fallback: Swissquote live BBO feed, TradingView Forex Scanner API, InstaForex.
"""
from __future__ import annotations

import json
import logging
from typing import Dict, Optional

import pandas as pd
import requests
import websocket

from config import EURUSD_DECIMALS, EURUSD_PIP
from data.gold import (
    TV_INTERVAL_MAP,
    TV_ORIGIN,
    TV_WS_URL,
    _rand_id,
    _tv_parse_frames,
    _tv_send,
)

logger = logging.getLogger(__name__)

EURUSD_TV_SYMBOLS = ("PEPPERSTONE:EURUSD", "ICMARKETS:EURUSD", "FX:EURUSD", "OANDA:EURUSD")
EURUSD_SWISSQUOTE_URL = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/EUR/USD"
EURUSD_TV_SCANNER_URL = "https://scanner.tradingview.com/forex/scan"
EURUSD_INSTAFOREX_URL = "https://quotes.instaforex.com/api/quotesTick?m=json&q=eurusd"


def fetch_fx_tv_candles(symbols: tuple[str, ...], interval: str, bars: int = 350, label: str = "EUR/USD") -> pd.DataFrame:
    """Fetch Spot FX OHLCV candles from TradingView WebSocket using ordered broker symbols."""
    tv_tf = TV_INTERVAL_MAP.get(interval, "60")
    last_err = None

    for symbol in symbols:
        ws = None
        try:
            ws = websocket.create_connection(TV_WS_URL, origin=TV_ORIGIN, timeout=12)
            cs = _rand_id("cs")
            _tv_send(ws, "set_auth_token", ["unauthorized_user_token"])
            _tv_send(ws, "chart_create_session", [cs, ""])
            _tv_send(
                ws,
                "resolve_symbol",
                [cs, "sds_sym_1", "=" + json.dumps({"symbol": symbol, "adjustment": "splits"})],
            )
            req_bars = min(bars, 5000)
            _tv_send(ws, "create_series", [cs, "sds_1", "s1", "sds_sym_1", tv_tf, req_bars, ""])

            candles: Dict[int, tuple] = {}

            def _read_chunk(chunk_timeout: float = 12.0) -> None:
                ws.settimeout(chunk_timeout)
                for _ in range(70):
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        break
                    if "~h~" in raw:
                        ws.send(raw)
                        continue
                    done = False
                    for obj in _tv_parse_frames(raw):
                        m = obj.get("m")
                        if m == "timescale_update":
                            items = obj["p"][1].get("sds_1", {}).get("s", [])
                            for item in items:
                                v = item["v"]
                                candles[int(v[0])] = (
                                    float(v[1]),
                                    float(v[2]),
                                    float(v[3]),
                                    float(v[4]),
                                    max(float(v[5]), 1.0) if len(v) > 5 else 1.0,
                                )
                        elif m == "series_completed":
                            done = True
                        elif m in ("series_error", "symbol_error"):
                            raise ValueError(f"TradingView error for {symbol}: {obj}")
                    if done:
                        break

            _read_chunk(12.0)
            extra_steps = 0
            while len(candles) < bars and bars > 5000 and extra_steps < 2:
                prev_len = len(candles)
                _tv_send(ws, "request_more_data", [cs, "sds_1", min(5000, bars - len(candles) + 500)])
                _read_chunk(3.0)
                extra_steps += 1
                if len(candles) == prev_len:
                    break

            if len(candles) >= 50:
                rows = [
                    {
                        "timestamp": pd.to_datetime(ts, unit="s"),
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "volume": vol,
                    }
                    for ts, (o, h, l, c, vol) in sorted(candles.items())
                ]
                df = pd.DataFrame(rows).set_index("timestamp").sort_index()
                df = df[~df.index.duplicated(keep="last")].dropna()
                if len(df) >= 50:
                    logger.info(f"Fetched {len(df)} {label} candles ({interval}) from {symbol}")
                    return df.tail(bars)
        except Exception as e:
            last_err = e
            logger.warning(f"TradingView {label} candles failed for {symbol} ({interval}): {e}")
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    raise RuntimeError(f"TradingView {label} candle fetch failed: {last_err}")


def _fetch_eurusd_tv_candles(interval: str, bars: int = 350) -> pd.DataFrame:
    """Fetch Spot EUR/USD OHLCV candles from TradingView WebSocket."""
    return fetch_fx_tv_candles(EURUSD_TV_SYMBOLS, interval, bars=bars, label="EUR/USD")


def get_eurusd_4h(limit: int = 350) -> pd.DataFrame:
    """4-hour EUR/USD candles."""
    return _fetch_eurusd_tv_candles("4h", limit)


def get_eurusd_1h(limit: int = 350) -> pd.DataFrame:
    """1-hour EUR/USD candles."""
    return _fetch_eurusd_tv_candles("1h", limit)


def get_eurusd_30m(limit: int = 300) -> pd.DataFrame:
    """30-minute EUR/USD candles."""
    return _fetch_eurusd_tv_candles("30m", limit)


def get_eurusd_15m(limit: int = 300) -> pd.DataFrame:
    """15-minute EUR/USD candles."""
    return _fetch_eurusd_tv_candles("15m", limit)


def get_eurusd_5m(limit: int = 400) -> pd.DataFrame:
    """5-minute EUR/USD candles."""
    return _fetch_eurusd_tv_candles("5m", limit)


def fetch_fx_tv_ws_quote(
    symbols: tuple[str, ...],
    decimals: int = EURUSD_DECIMALS,
    pip: float = EURUSD_PIP,
    label: str = "EUR/USD",
) -> Optional[Dict]:
    """Fetch real-time Spot FX ECN quote from TradingView WebSocket."""
    ws = None
    try:
        ws = websocket.create_connection(TV_WS_URL, origin=TV_ORIGIN, timeout=8)
        qs = _rand_id("qs")
        _tv_send(ws, "set_auth_token", ["unauthorized_user_token"])
        _tv_send(ws, "quote_create_session", [qs])
        _tv_send(ws, "quote_add_symbols", [qs, *symbols])

        quotes: Dict[str, dict] = {}
        primary = symbols[0]
        for _ in range(25):
            raw = ws.recv()
            if "~h~" in raw:
                ws.send(raw)
                continue
            for obj in _tv_parse_frames(raw):
                if obj.get("m") == "qsd":
                    sym = obj["p"][1].get("n")
                    vals = obj["p"][1].get("v", {})
                    if sym:
                        quotes.setdefault(sym, {}).update(vals)
            pq = quotes.get(primary, {})
            if "lp" in pq and ("chp" in pq or "prev_close_price" in pq):
                break

        for sym in symbols:
            q = quotes.get(sym)
            if q and q.get("lp"):
                price = float(q["lp"])
                prev_close = q.get("prev_close_price")
                if q.get("chp") is not None:
                    chp = float(q["chp"])
                elif prev_close:
                    chp = ((price / float(prev_close)) - 1.0) * 100.0
                else:
                    chp = 0.0
                result = {
                    "price": round(price, decimals),
                    "change_24h": round(chp, 2),
                    "source": q.get("original_name", sym),
                }
                # Only expose Bid/Ask when the feed actually provides them;
                # fabricating bid=ask=price would hide real spread from risk_guard.
                bid_raw, ask_raw = q.get("bid"), q.get("ask")
                if bid_raw not in (None, "") and ask_raw not in (None, ""):
                    try:
                        bid, ask = float(bid_raw), float(ask_raw)
                    except (TypeError, ValueError):
                        bid = ask = 0.0
                    if bid > 0 and ask > 0:
                        if ask < bid:
                            bid, ask = ask, bid
                        result["bid"] = round(bid, decimals)
                        result["ask"] = round(ask, decimals)
                        result["spread_pips"] = round(max(0.0, ask - bid) / pip, 2)
                return result
    except Exception as e:
        logger.warning(f"TV WS {label} quote failed: {e}")
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
    return None


def _get_eurusd_tv_ws_quote() -> Optional[Dict]:
    """Fetch real-time Spot EUR/USD ECN quote from TradingView WebSocket."""
    return fetch_fx_tv_ws_quote(EURUSD_TV_SYMBOLS, EURUSD_DECIMALS, EURUSD_PIP, label="EUR/USD")


def _get_eurusd_swissquote_quote() -> Optional[Dict]:
    """Fallback: Swissquote real-time EUR/USD institutional forex feed."""
    try:
        r = requests.get(EURUSD_SWISSQUOTE_URL, timeout=5)
        r.raise_for_status()
        data = r.json()
        profiles = data[0]["spreadProfilePrices"]
        best_p = min(profiles, key=lambda x: x["ask"] - x["bid"])
        mid = (float(best_p["bid"]) + float(best_p["ask"])) / 2.0
        return {
            "price": round(mid, EURUSD_DECIMALS),
            "change_24h": 0.0,
            "bid": round(float(best_p["bid"]), EURUSD_DECIMALS),
            "ask": round(float(best_p["ask"]), EURUSD_DECIMALS),
            "source": "Swissquote EUR/USD",
        }
    except Exception as e:
        logger.warning(f"Swissquote EUR/USD quote failed: {e}")
    return None


def _get_eurusd_tv_scanner_quote() -> Optional[Dict]:
    """Fallback: TradingView HTTP Forex Scanner quote for ECN EUR/USD."""
    try:
        r = requests.post(
            EURUSD_TV_SCANNER_URL,
            json={"symbols": {"tickers": list(EURUSD_TV_SYMBOLS)}, "columns": ["close", "change"]},
            timeout=5,
        )
        r.raise_for_status()
        rows = r.json().get("data", [])
        by_sym = {row.get("s"): row.get("d") for row in rows if row.get("s") and row.get("d")}
        for sym in EURUSD_TV_SYMBOLS:
            d = by_sym.get(sym)
            if d:
                return {
                    "price": round(float(d[0]), EURUSD_DECIMALS),
                    "change_24h": round(float(d[1] or 0.0), 2),
                    "source": sym,
                }
    except Exception as e:
        logger.warning(f"TV Forex Scanner EUR/USD quote failed: {e}")
    return None


def get_eurusd_price() -> dict:
    """Get exact real-time Spot EUR/USD quote."""
    res = _get_eurusd_tv_ws_quote()
    if res and res["price"] > 0:
        if res.get("bid") is not None and res.get("ask") is not None:
            return res
        # TV gave price but no Bid/Ask: borrow spread from Swissquote so the
        # risk guard can verify spread instead of blocking every entry.
        res_sq = _get_eurusd_swissquote_quote()
        if res_sq and res_sq.get("bid") is not None and res_sq.get("ask") is not None:
            res = {**res, "bid": res_sq["bid"], "ask": res_sq["ask"],
                   "spread_pips": res_sq.get("spread_pips")}
            return res
        return res  # risk_guard (blocking mode) will surface the missing quote

    res_tv = _get_eurusd_tv_scanner_quote()
    res_sq = _get_eurusd_swissquote_quote()

    if res_sq and res_sq["price"] > 0:
        if res_tv:
            res_sq["change_24h"] = res_tv["change_24h"]
        return res_sq

    if res_tv and res_tv["price"] > 0:
        return res_tv

    try:
        r = requests.get(EURUSD_INSTAFOREX_URL, timeout=5)
        r.raise_for_status()
        item = r.json()[0]
        mid = (float(item["bid"]) + float(item["ask"])) / 2.0
        return {
            "price": round(mid, EURUSD_DECIMALS),
            "change_24h": round(float(item.get("change", 0.0)), 2),
            "bid": round(float(item["bid"]), EURUSD_DECIMALS),
            "ask": round(float(item["ask"]), EURUSD_DECIMALS),
            "source": "InstaForex EURUSD",
        }
    except Exception as e:
        logger.warning(f"InstaForex EUR/USD quote failed: {e}")

    raise RuntimeError("All real-time EUR/USD quote feeds failed.")
