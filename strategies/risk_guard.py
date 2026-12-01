"""
Non-blocking market risk & event proximity assessment (advisory warnings only).
Evaluates spread and proximity to High-Impact USD economic releases without
altering strategy entry rules or suppressing demo signals unless explicitly enabled.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple


def assess_market_risk(
    price: Dict[str, Any],
    news: Optional[List[Dict[str, Any]]] = None,
    now_utc: Optional[datetime] = None,
    news_window_before_min: int = 30,
    news_window_after_min: int = 15,
    max_spread_alert: float = 1.50,
    pip_size: float = 1.0,
    spread_digits: int = 2,
    currencies: Optional[Iterable[str]] = None,
    block_on_warning: bool = False,
) -> Dict[str, Any]:
    """
    Inspect current bid/ask spread and proximity to High-Impact economic events.
    When `block_on_warning=True` (used for EUR/USD), sets `blocked=True` and
    `block_reason` when spread or high-impact news blackout thresholds trip.
    """
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    allowed_currencies = {c.upper() for c in currencies} if currencies else None
    is_pips = pip_size < 0.01

    spread: Optional[float] = None
    spread_warning = ""
    bid = price.get("bid")
    ask = price.get("ask")
    if bid is not None and ask is not None:
        try:
            raw_diff = float(ask) - float(bid)
            if raw_diff >= 0:
                spread = round(raw_diff / pip_size, spread_digits)
                if spread > max_spread_alert:
                    if is_pips:
                        spread_warning = f"⚠️ اسپرد بالا ({spread:.1f} pips > {max_spread_alert:.1f} pips)"
                    else:
                        spread_warning = f"⚠️ اسپرد بالا (${spread:.2f} > ${max_spread_alert:.2f})"
        except (TypeError, ValueError):
            pass

    nearby_event: Optional[Dict[str, Any]] = None
    best_abs_min: Optional[float] = None
    news_warning = ""

    for ev in (news or []):
        if str(ev.get("impact", "")).strip() != "High":
            continue
        ev_ccy = str(ev.get("country", "USD")).upper()
        if allowed_currencies and ev_ccy not in allowed_currencies:
            continue
        date_utc = ev.get("date_utc")
        if not date_utc:
            continue
        try:
            ev_dt = datetime.fromisoformat(str(date_utc).replace("Z", "+00:00"))
            if ev_dt.tzinfo is None:
                ev_dt = ev_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

        delta_min = (ev_dt - now).total_seconds() / 60.0
        if -news_window_after_min <= delta_min <= news_window_before_min:
            abs_min = abs(delta_min)
            if best_abs_min is None or abs_min < best_abs_min:
                best_abs_min = abs_min
                nearby_event = {
                    "title": ev.get("title", f"{ev_ccy} High Impact"),
                    "country": ev_ccy,
                    "tehran_time": ev.get("tehran_time", "--:--"),
                    "minutes_until": round(delta_min, 1),
                    "impact": "High",
                }

    if nearby_event is not None:
        mins = nearby_event["minutes_until"]
        t_str = nearby_event["tehran_time"]
        title = nearby_event["title"]
        ccy = nearby_event.get("country", "USD")
        if mins > 0:
            news_warning = f"⚠️ {int(round(mins))} دقیقه تا خبر مهم {ccy}: {title} ({t_str})"
        else:
            news_warning = f"⚠️ خبر مهم {ccy} ({title} - {t_str}) در جریان/تازه‌منتشر است"

    reasons = [w for w in (news_warning, spread_warning) if w]
    blocked = bool(block_on_warning and reasons)
    block_reason = " | ".join(reasons) if blocked else ""

    return {
        "spread": spread,
        "spread_unit": "pips" if is_pips else "$",
        "spread_warning": spread_warning,
        "news_warning": news_warning,
        "nearby_high_news": nearby_event,
        "blocked": blocked,
        "block_reason": block_reason,
    }


def check_daily_loss_guard(
    signals: Optional[List[Dict[str, Any]]],
    symbol: str = "EUR/USD",
    max_daily_loss_r: float = 2.0,
    max_daily_sl: int = 2,
    now_utc: Optional[datetime] = None,
) -> Tuple[bool, str]:
    """
    Daily circuit breaker: halt new entries for the rest of the UTC day if
    realized daily PnL <= -max_daily_loss_r OR daily SL count >= max_daily_sl.
    """
    if not signals:
        return False, ""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    today_prefix = now.strftime("%Y-%m-%d")

    daily_r = 0.0
    sl_count = 0
    for sig in signals:
        if sig.get("symbol", "XAU/USD") != symbol:
            continue
        ts_str = str(sig.get("timestamp_utc") or "")
        if not ts_str.startswith(today_prefix):
            continue
        out = sig.get("be_outcome") or sig.get("auto_outcome", "OPEN")
        if out == "TP_HIT":
            daily_r += float(sig.get("rr_ratio") or 1.5)
        elif out == "SL_HIT":
            daily_r -= 1.0
            sl_count += 1

    if sl_count >= max_daily_sl:
        return True, f"🛑 سقف {max_daily_sl} استاپ روزانه پر شد (توقف تا فردا)"
    if daily_r <= -abs(max_daily_loss_r):
        return True, f"🛑 سقف ضرر روزانه ({daily_r:+.1f}R <= -{abs(max_daily_loss_r):.1f}R) پر شد"
    return False, ""
