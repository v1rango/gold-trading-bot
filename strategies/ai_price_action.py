"""
AI Price-Action test engine (Gemini) — 2-week forward test.

Design:
  - One BATCH call per newly closed 30M bar covering the eligible symbols
    (EUR/USD, GBP/USD, BTC/USD). The model receives compact snapshot data
    (closed 30M/1H candles + indicator summary + spread/news context) and
    returns one strict-JSON decision per symbol: BUY / SELL / NONE.
  - Deterministic code guardrails always apply around the model: entry must be
    near live price, SL distance within per-symbol bounds, RR >= 1.3,
    confidence >= AI_MIN_CONFIDENCE. Spread/news/dedup/flat rules live in
    strategies/scan_runner.py (run_ai_scan), same as the coded engines.
  - Triggering is bar-based, not wall-clock: run_ai_scan (called from the
    regular 5-minute wakes) only calls Gemini when a NEW 30M bar has closed
    since the last analyzed bar AND that bar is still fresh (<=20 min old).
    Missed/stale bars are skipped deliberately — never chase a stale signal.
  - If GEMINI_API_KEY is unset or the call fails, the engine stays silent.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import pandas as pd
import requests

from config import (
    AI_MIN_CONFIDENCE,
    AI_MODEL,
    AI_THINKING_LEVEL,
    CLOUDFLARE_AI_MODEL,
    CLOUDFLARE_REASONING_EFFORT,
)

logger = logging.getLogger(__name__)

AI_STRATEGY_NAME = "تحلیل تستی گوگل (AI Price Action)"

# key -> validation/context spec. "unit" = price size of 1 pip (FX) or $1 (BTC).
AI_SYMBOL_SPECS = {
    "EURUSD": {"label": "EUR/USD", "decimals": 5, "unit": 0.0001, "min_sl_units": 8.0, "max_sl_units": 30.0},
    "GBPUSD": {"label": "GBP/USD", "decimals": 5, "unit": 0.0001, "min_sl_units": 10.0, "max_sl_units": 35.0},
    "BTCUSD": {"label": "BTC/USD", "decimals": 2, "unit": 1.0, "min_sl_units": 80.0, "max_sl_units": 800.0},
}

_GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_CF_CHAT_URL = "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions"


def _last_indicators(df: pd.DataFrame) -> dict:
    if df is None or len(df) < 2:
        return {}
    r = df.iloc[-2]
    out = {}
    for col in ("ema_20", "ema_50", "ema_200", "rsi", "adx", "atr", "vwap"):
        if col in df.columns and not pd.isna(r[col]):
            out[col] = round(float(r[col]), 5)
    return out


def compute_key_levels(df_daily_closed: pd.DataFrame, live_price: float, decimals: int) -> dict:
    """Nearest multi-week swing support/resistance from CLOSED daily bars.

    Fixes the failure mode where the model targets through a major level it
    cannot see in the 30M/1H snapshot window (e.g. a 3-month unbroken low).
    """
    out: dict = {}
    if df_daily_closed is None or len(df_daily_closed) < 20 or not live_price:
        return out
    from strategies.indicators import find_swing_levels

    supports, resistances = find_swing_levels(df_daily_closed, lookback=90, decimals=decimals)
    below = [s for s in supports if s < live_price]
    above = [r for r in resistances if r > live_price]
    if below:
        out["nearest_support_below"] = max(below)
        out["supports_nearest_first"] = sorted(below, reverse=True)[:3]
    if above:
        out["nearest_resistance_above"] = min(above)
        out["resistances_nearest_first"] = sorted(above)[:3]
    return out


def _candles_tail(df: pd.DataFrame, n: int, decimals: int) -> list:
    closed = df.iloc[:-1].tail(n)  # exclude forming bar
    rows = []
    for ts, bar in closed.iterrows():
        rows.append([
            pd.Timestamp(ts).strftime("%m-%d %H:%M"),
            round(float(bar["open"]), decimals),
            round(float(bar["high"]), decimals),
            round(float(bar["low"]), decimals),
            round(float(bar["close"]), decimals),
        ])
    return rows


def build_snapshot(
    symbol_key: str,
    df30: pd.DataFrame,
    df1h: Optional[pd.DataFrame],
    price_info: dict,
    upcoming_news: list,
    now_utc: Optional[datetime] = None,
    df_daily: Optional[pd.DataFrame] = None,
) -> dict:
    """Compact, token-lean snapshot of CLOSED candles only (forming bar excluded)."""
    spec = AI_SYMBOL_SPECS[symbol_key]
    dec = spec["decimals"]
    now = now_utc or datetime.now(timezone.utc)
    snap: dict = {
        "symbol": spec["label"],
        "live_price": price_info.get("price"),
        "bid": price_info.get("bid"),
        "ask": price_info.get("ask"),
        "now_utc": now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "candles_30m": _candles_tail(df30, 60, dec),
        "indicators_30m_last_closed": _last_indicators(df30),
        "upcoming_high_impact_news_60m": upcoming_news,
    }
    if df1h is not None and len(df1h) >= 2:
        snap["candles_1h"] = _candles_tail(df1h, 36, dec)
        snap["indicators_1h_last_closed"] = _last_indicators(df1h)
    if df_daily is not None and len(df_daily) >= 21 and price_info.get("price"):
        levels = compute_key_levels(df_daily.iloc[:-1], float(price_info["price"]), dec)
        if levels:
            snap["key_levels_daily"] = levels
    # Day-range position from today's closed 30M bars (UTC day)
    try:
        closed30 = df30.iloc[:-1]
        last_ts = closed30.index[-1]
        today = closed30[closed30.index.date == pd.Timestamp(last_ts).date()]
        if len(today) >= 4:
            hi, lo = float(today["high"].max()), float(today["low"].min())
            if hi > lo:
                snap["day_range_position"] = round((float(today.iloc[-1]["close"]) - lo) / (hi - lo), 2)
    except Exception:
        pass
    return snap


def _decision_schema(symbol_keys: list) -> dict:
    per_symbol = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["BUY", "SELL", "NONE"]},
            "confidence": {"type": "integer"},
            "entry": {"type": "number"},
            "stop_loss": {"type": "number"},
            "take_profit": {"type": "number"},
            "reason": {"type": "string"},
        },
        "required": ["action", "confidence", "entry", "stop_loss", "take_profit", "reason"],
    }
    return {
        "type": "object",
        "properties": {
            "symbols": {
                "type": "object",
                "properties": {k: per_symbol for k in symbol_keys},
                "required": list(symbol_keys),
            }
        },
        "required": ["symbols"],
    }


_PROMPT_HEADER = """You are a discretionary PRICE ACTION analyst for intraday FX/BTC.
You receive, per symbol, CLOSED candles only (30m primary, 1h context), indicator summary of the last closed candle, live bid/ask, day-range position (0=day low, 1=day high), and high-impact news in the next 60 minutes.

Judge ONLY from price structure: swing highs/lows, trend (HH/HL vs LH/LL), break of structure, liquidity sweeps, failed breakouts, rejection/engulfing confirmations, and location (range edge / supply-demand zone vs middle of nowhere).

Rules:
- Default is NONE. Only output BUY/SELL with a complete setup: clear structure, a confirmation candle, entry near current live price, stop_loss beyond the structural invalidation, take_profit at a real opposing level with reward/risk >= 1.5.
- NEVER trade (NONE) in the middle of a range, into high-impact news within 15 minutes, or when the setup needs hope instead of confirmation.
- take_profit must be AT or BEFORE the nearest major daily swing level in key_levels_daily (support below for SELL, resistance above for BUY). Never target through an unbroken multi-week support/resistance.
- confidence must be honest (0-100). If in doubt, NONE.
- For NONE, still return numeric entry/stop_loss/take_profit (use live price for all three).
- reason: max 20 words, in Persian.
Return exactly the requested JSON schema for every symbol key given.
"""


def build_prompt(snapshots: dict) -> str:
    payload = {k: snapshots[k] for k in snapshots}
    return _PROMPT_HEADER + "\nDATA (JSON):\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _extract_json_object(raw_text: str) -> dict:
    """Strip <think> blocks / markdown code fences and parse JSON object cleanly."""
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").lstrip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].lstrip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise
        parsed = json.loads(cleaned[start:end + 1])
    if not isinstance(parsed, dict) or not isinstance(parsed.get("symbols"), dict):
        raise RuntimeError("AI response missing 'symbols' object")
    return parsed


def call_gemini_batch(
    snapshots: dict,
    api_key: str,
    model: str = AI_MODEL,
    thinking_level: str = AI_THINKING_LEVEL,
    timeout: int = 90,
) -> dict:
    """One structured-output Gemini call for all snapshots. Raises on any failure."""
    if not snapshots:
        return {"symbols": {}}
    body = {
        "contents": [{"parts": [{"text": build_prompt(snapshots)}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 2500,
            "responseMimeType": "application/json",
            "responseSchema": _decision_schema(list(snapshots.keys())),
            "thinkingConfig": {"thinkingLevel": thinking_level},
        },
    }
    resp = requests.post(
        _GEMINI_URL.format(model=model),
        json=body,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    try:
        cand = data["candidates"][0]
        parts = cand["content"]["parts"]
        # Gemini thinking models can emit thought=True parts before the JSON answer.
        non_thought = [p.get("text", "") for p in parts if not p.get("thought")]
        text = "".join(non_thought if non_thought else [p.get("text", "") for p in parts]).strip()
        return _extract_json_object(text)
    except Exception as exc:
        fin = (data.get("candidates") or [{}])[0].get("finishReason", "?")
        raise RuntimeError(f"Gemini response parse failed (finish={fin}): {exc}") from exc


def call_cloudflare_batch(
    snapshots: dict,
    api_token: str,
    account_id: str,
    model: str = CLOUDFLARE_AI_MODEL,
    reasoning_effort: str = CLOUDFLARE_REASONING_EFFORT,
    timeout: int = 90,
) -> dict:
    """One structured-output Cloudflare Workers AI OpenAI-compatible chat batch call."""
    if not snapshots:
        return {"symbols": {}}

    symbol_keys = list(snapshots.keys())
    user_payload = (
        "DATA (JSON):\n"
        + json.dumps(snapshots, ensure_ascii=False, separators=(",", ":"))
        + f"\nReturn strict JSON object with key 'symbols' containing keys: {symbol_keys}."
    )
    base_body = {
        "model": model,
        "messages": [
            {"role": "system", "content": _PROMPT_HEADER},
            {"role": "user", "content": user_payload},
        ],
        "temperature": 0.2,
        "max_tokens": 2500,
        "reasoning_effort": reasoning_effort,
    }
    url = _CF_CHAT_URL.format(account_id=account_id)
    headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}

    body_schema = {
        **base_body,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "trade_decisions",
                "strict": True,
                "schema": _decision_schema(symbol_keys),
            },
        },
    }
    resp = requests.post(url, json=body_schema, headers=headers, timeout=timeout)
    if resp.status_code == 400:
        # Fallback if model rejects strict json_schema format
        body_json = {**base_body, "response_format": {"type": "json_object"}}
        resp = requests.post(url, json=body_json, headers=headers, timeout=timeout)

    if resp.status_code != 200:
        raise RuntimeError(f"Cloudflare AI HTTP {resp.status_code}: {resp.text[:300]}")

    data = resp.json()
    try:
        if isinstance(data.get("choices"), list) and data["choices"]:
            msg = data["choices"][0].get("message") or {}
            text = str(msg.get("content") or "")
        elif isinstance(data.get("result"), dict):
            text = str(data["result"].get("response") or data["result"].get("content") or "")
        else:
            raise ValueError("Missing choices/result in Cloudflare response")
        return _extract_json_object(text)
    except Exception as exc:
        raise RuntimeError(f"Cloudflare AI response parse failed: {exc}") from exc


def validate_decisions_with_reasons(payload: dict, contexts: dict) -> tuple[list, dict]:
    """
    Apply deterministic guardrails to raw AI decisions and return `(accepted, summary_by_symbol)`.
    """
    accepted: list = []
    summary: dict = {}
    symbols = payload.get("symbols") or {}
    for key, ctx in contexts.items():
        spec = AI_SYMBOL_SPECS.get(key)
        dec = symbols.get(key)
        if spec is None or not isinstance(dec, dict):
            summary[key] = "missing_decision"
            continue
        action = str(dec.get("action", "NONE")).upper()
        try:
            confidence = int(round(float(dec.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0
        raw_reason = str(dec.get("reason", ""))[:60]

        if action not in ("BUY", "SELL"):
            summary[key] = f"NONE(conf={confidence}): {raw_reason}"
            continue
        try:
            entry = float(dec["entry"])
            sl = float(dec["stop_loss"])
            tp = float(dec["take_profit"])
        except (TypeError, ValueError, KeyError):
            summary[key] = f"{action}_invalid_numbers"
            continue
        if confidence < int(ctx.get("min_confidence", AI_MIN_CONFIDENCE)):
            summary[key] = f"{action}_rejected(conf={confidence}<{int(ctx.get('min_confidence', AI_MIN_CONFIDENCE))})"
            continue
        live = float(ctx["live_price"])
        atr30 = float(ctx.get("atr30") or 0.0)
        tol = atr30 if atr30 > 0 else abs(entry - sl)
        if tol <= 0 or abs(entry - live) > tol:
            summary[key] = f"{action}_rejected(entry_drift)"
            continue  # stale/fantasy entry zone: only immediate market setups in this test
        unit = spec["unit"]
        risk_units = abs(entry - sl) / unit
        reward_units = abs(tp - entry) / unit
        if not (spec["min_sl_units"] <= risk_units <= spec["max_sl_units"]):
            summary[key] = f"{action}_rejected(sl={risk_units:.1f} outside [{spec['min_sl_units']},{spec['max_sl_units']}])"
            continue
        if action == "BUY" and not (sl < entry < tp):
            summary[key] = f"{action}_rejected(sl_tp_order)"
            continue
        if action == "SELL" and not (tp < entry < sl):
            summary[key] = f"{action}_rejected(sl_tp_order)"
            continue
        rr = reward_units / risk_units if risk_units > 0 else 0.0
        if rr < 1.3:
            summary[key] = f"{action}_rejected(rr={rr:.2f}<1.3)"
            continue
        # Never let the model target through a major daily swing level.
        tol = 0.25 * atr30 if atr30 > 0 else 0.0
        support_below = ctx.get("support_below")
        resistance_above = ctx.get("resistance_above")
        if action == "SELL" and support_below is not None and tp < float(support_below) - tol:
            summary[key] = f"{action}_rejected(tp_through_support@{support_below})"
            continue
        if action == "BUY" and resistance_above is not None and tp > float(resistance_above) + tol:
            summary[key] = f"{action}_rejected(tp_through_resistance@{resistance_above})"
            continue
        decimals = spec["decimals"]
        summary[key] = f"{action}_ACCEPTED(conf={confidence},RR={rr:.2f})"
        accepted.append({
            "symbol_key": key,
            "symbol": spec["label"],
            "decimals": decimals,
            "direction": action,
            "entry": round(entry, decimals),
            "stop_loss": round(sl, decimals),
            "take_profit": round(tp, decimals),
            "rr_ratio": round(rr, 2),
            "confidence": confidence,
            "reason": str(dec.get("reason", ""))[:120],
            "risk_units": round(risk_units, 2),
            "unit": unit,
        })
    return accepted, summary


def validate_decisions(payload: dict, contexts: dict) -> list:
    """
    Apply deterministic guardrails to raw AI decisions.
    contexts: {KEY: {"live_price": float, "atr30": float (price units), "min_confidence": int}}
    Returns accepted decision records (price levels rounded to symbol decimals).
    """
    accepted, _ = validate_decisions_with_reasons(payload, contexts)
    return accepted


def should_analyze(last_done_bar_key: Optional[str], bar_close_ts, now_utc: datetime, max_age_min: float = 20) -> bool:
    """True only for a NEW closed bar that is still fresh (<=max_age_min old)."""
    bar_key = str(bar_close_ts)
    if last_done_bar_key == bar_key:
        return False
    close_dt = pd.Timestamp(bar_close_ts).to_pydatetime()
    if close_dt.tzinfo is None:
        close_dt = close_dt.replace(tzinfo=timezone.utc)
    age_min = (now_utc - close_dt).total_seconds() / 60.0
    return -2 <= age_min <= max_age_min
