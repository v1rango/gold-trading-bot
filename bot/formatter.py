"""
Telegram message formatter — Minimal Persian trading notifications.
"""
from datetime import datetime
import re
from typing import List, Optional, Tuple
import pytz

from strategies.signals import TradingSignal

TEHRAN_TZ = pytz.timezone("Asia/Tehran")
_DIVIDER = "━━━━━━━━━━━━━━"


def _clean_md_text(text: str) -> str:
    """Clean Markdown-sensitive characters so Telegram legacy Markdown links parse reliably."""
    cleaned = str(text or "").replace("[", "(").replace("]", ")")
    return re.sub(r"[*_`]", "", cleaned)


def _now() -> str:
    return datetime.now(TEHRAN_TZ).strftime("%d %b %Y | %H:%M")


def _format_price(val: float, decimals: int = 2, is_fx: bool = False) -> str:
    if is_fx:
        return f"{val:.{decimals}f}"
    return f"${val:,.{decimals}f}"


def _format_signed_usd(val: float) -> str:
    return f"+${val:.2f}" if val >= 0 else f"-${abs(val):.2f}"


def _format_win_rate(wr: float) -> str:
    return f"{wr:.0f}%" if abs(wr - round(wr)) < 0.05 else f"{wr:.1f}%"


def _format_lot_rows(lot_breakdown: list) -> str:
    lines = ["💰 سود بر اساس حجم معاملات", "حجم لات سود / زیان"]
    for row in lot_breakdown:
        lot = float(row.get("lot", 0.0))
        net_usd = float(row.get("net_usd", 0.0))
        lines.append(f"{lot:.2f} {_format_signed_usd(net_usd)}")
    return "\n".join(lines)


def format_signal(sig: TradingSignal, market_price: dict, risk_info: dict | None = None) -> str:
    direction = sig.direction
    is_buy = direction == "BUY"
    sym = getattr(sig, "symbol", "XAU/USD") or "XAU/USD"
    decimals = int(getattr(sig, "decimals", 5 if sym in ("EUR/USD", "GBP/USD") else 2))
    is_fx = sym in ("EUR/USD", "GBP/USD") or decimals >= 4

    dir_emoji = "📈" if is_buy else "📉"
    is_limit = str(getattr(sig, "order_type", "MARKET") or "MARKET").upper() == "LIMIT"
    if is_limit:
        dir_text = "BUY LIMIT | خرید لیمیت" if is_buy else "SELL LIMIT | فروش لیمیت"
    else:
        dir_text = "BUY | خرید" if is_buy else "SELL | فروش"

    entry = sig.entry
    tp = sig.take_profit
    sl = sig.stop_loss

    if is_fx:
        tp_delta = ((tp - entry) if is_buy else (entry - tp)) / 0.0001
        sl_delta = ((sl - entry) if is_buy else (entry - sl)) / 0.0001
        tp_delta_str = f"{tp_delta:+.1f} pips"
        sl_delta_str = f"{sl_delta:+.1f} pips"
    else:
        tp_pct = (((tp - entry) / entry) * 100) if is_buy else (((entry - tp) / entry) * 100)
        sl_pct = (((sl - entry) / entry) * 100) if is_buy else (((entry - sl) / entry) * 100)
        tp_delta_str = f"{tp_pct:+.2f}%"
        sl_delta_str = f"{sl_pct:+.2f}%"

    sig_num = getattr(sig, "signal_num", None)
    symbol_line = f"💱 نماد معاملاتی: {sym} | سیگنال #{sig_num}" if sig_num is not None else f"💱 نماد معاملاتی: {sym}"
    strat_name = _clean_md_text(getattr(sig, "strategy_name", "") or "")
    tf_name = _clean_md_text(getattr(sig, "timeframe", "") or "")
    strategy_line = (
        f"\n📌 استراتژی: {strat_name} ({tf_name})"
        if (strat_name and tf_name)
        else (f"\n📌 استراتژی: {strat_name}" if strat_name else "")
    )

    warnings = []
    if risk_info:
        if risk_info.get("spread_warning"):
            warnings.append(_clean_md_text(risk_info["spread_warning"]))
        if risk_info.get("news_warning"):
            warnings.append(_clean_md_text(risk_info["news_warning"]))
    warn_block = ("\n" + "\n".join(warnings)) if warnings else ""

    is_kheyanatkar = "زن خیانتکار" in (getattr(sig, "strategy_name", "") or "")
    header_line = (
        "سیگنال جدید(استراتژی زن خیانتکار) 🚨\n"
        if is_kheyanatkar
        else "🚨 سیگنال معاملاتی جدید 🥶\n"
    )

    valid_min = int(getattr(sig, "valid_minutes", 0) or 0)
    entry_label = "🎯 سفارش لیمیت (ENTRY)" if is_limit else "🎯 نقطه ورود"
    limit_line = f"\n⏳ اعتبار سفارش: {valid_min} دقیقه (فقط تا زمان اعتبار وارد شوید)" if (is_limit and valid_min > 0) else ""

    return (
        f"{header_line}"
        f"{_DIVIDER}\n"
        f"{symbol_line}"
        f"{strategy_line}\n"
        f"{dir_emoji} جهت معامله: {dir_text}\n"
        f"{_DIVIDER}\n"
        f"💰 قیمت لحظه‌ای: {_format_price(float(market_price['price']), decimals, is_fx)}\n"
        f"{entry_label}: {_format_price(entry, decimals, is_fx)}\n"
        f"🏆 حد سود (TP): {_format_price(tp, decimals, is_fx)} ({tp_delta_str})\n"
        f"🛑 حد ضرر (SL): {_format_price(sl, decimals, is_fx)} ({sl_delta_str})\n"
        f"{_DIVIDER}\n"
        f"⚖️ ریسک به ریوارد: 1 : {sig.rr_ratio:.1f}\n"
        f"📊 احتمال موفقیت تخمینی: {sig.win_probability:.0f}%\n"
        f"🕒 زمان صدور: {_now()}"
        f"{limit_line}"
        f"{warn_block}"
    )


def format_manual_status(
    market_price: dict,
    curr_1h,
    reason: str,
    htf_bias: str = "",
    symbol: str = "XAU/USD",
    decimals: int = 2,
    engine_note: str = "در حال رصد ۴ موتور معاملاتی (5M/15M/30M/1H) — فعلاً ستاپ باکیفیت آماده نیست.",
) -> str:
    """Format manual scan market report when no trade signal triggers."""
    is_fx = symbol in ("EUR/USD", "GBP/USD") or decimals >= 4
    src = _clean_md_text(market_price.get("source", symbol))
    bid_ask = ""
    if market_price.get("bid") is not None and market_price.get("ask") is not None:
        b = _format_price(float(market_price["bid"]), decimals, is_fx)
        a = _format_price(float(market_price["ask"]), decimals, is_fx)
        bid_ask = f"\nBid: {b} | Ask: {a}"
    bias_line = f"🧭 روند کلان: {_clean_md_text(htf_bias)}\n" if htf_bias else ""
    return (
        f"🔍 وضعیت لحظه‌ای | {symbol}\n"
        f"{_DIVIDER}\n"
        f"💰 قیمت: {_format_price(float(market_price['price']), decimals, is_fx)} ({src}){bid_ask}\n"
        f"{bias_line}"
        f"📈 قدرت روند: ADX {curr_1h['adx']:.1f} | RSI {curr_1h['rsi']:.1f}\n"
        f"📊 وضعیت: {_clean_md_text(reason)}\n"
        f"{_DIVIDER}\n"
        f"ℹ️ {_clean_md_text(engine_note)}\n"
        f"🕒 {_now()}"
    )


def _format_extra_report_section(title: str, stats: dict, empty_text: str) -> str:
    if not stats or stats.get("total", 0) == 0:
        return (
            f"\n{_DIVIDER}\n"
            f"🧩 بخش مجزا: {title}\n"
            f"{empty_text}"
        )

    total = stats.get("total", 0)
    tp_c = stats.get("tp_count", 0)
    sl_c = stats.get("sl_count", 0)
    unknown_c = stats.get("unknown_count", stats.get("be_count", 0) + stats.get("open_count", 0))
    wr_str = _format_win_rate(float(stats.get("win_rate", 0.0)))
    unknown_line = f"⏳ وضعیت نامعلوم: {unknown_c}\n" if unknown_c > 0 else ""
    return (
        f"\n{_DIVIDER}\n"
        f"🧩 بخش مجزا: {title}\n"
        f"کل معاملات: {total} | 🎯 موفق: {tp_c} | 🛑 ناموفق: {sl_c}\n"
        f"{unknown_line}"
        f"📈 نرخ موفقیت: {wr_str}\n"
        f"{_format_lot_rows(stats.get('lot_breakdown', []))}"
    )


def format_sleep_message(
    market_price: dict,
    symbol: str = "XAU/USD",
    decimals: int = 2,
    stats: Optional[dict] = None,
    session_date_label: Optional[str] = None,
    extra_sections: Optional[List[Tuple[str, dict]]] = None,
) -> str:
    """End-of-day trading performance report & last price."""
    is_fx = symbol in ("EUR/USD", "GBP/USD") or decimals >= 4
    date_label = session_date_label or (stats.get("date_label") if stats else None) or datetime.now(TEHRAN_TZ).strftime("%d %b %Y")
    price_str = _format_price(float(market_price["price"]), decimals, is_fx)
    extra_block = "".join(
        _format_extra_report_section(sec_title, sec_stats, "امروز معامله‌ای ثبت نشد.")
        for sec_title, sec_stats in (extra_sections or [])
    )

    if not stats or stats.get("total", 0) == 0:
        return (
            "🌙 گزارش پایان روز معاملاتی\n"
            f"{symbol} | {date_label}\n"
            f"{_DIVIDER}\n"
            "امروز معامله‌ای ثبت نشد."
            f"{extra_block}\n"
            f"{_DIVIDER}\n"
            f"💹 آخرین قیمت: {price_str}"
        )

    total = stats.get("total", 0)
    tp_c = stats.get("tp_count", 0)
    sl_c = stats.get("sl_count", 0)
    unknown_c = stats.get("unknown_count", stats.get("be_count", 0) + stats.get("open_count", 0))
    wr_str = _format_win_rate(float(stats.get("win_rate", 0.0)))
    unknown_line = f"⏳ وضعیت نامعلوم: {unknown_c}\n" if unknown_c > 0 else ""

    lot_rows = stats.get("lot_breakdown") or [
        {"lot": 0.01, "net_usd": 0.0},
        {"lot": 0.02, "net_usd": 0.0},
        {"lot": 0.03, "net_usd": 0.0},
    ]

    return (
        "🌙 گزارش پایان روز معاملاتی\n"
        f"{symbol} | {date_label}\n"
        f"{_DIVIDER}\n"
        "📊 خلاصه عملکرد امروز\n"
        f"کل معاملات: {total}\n"
        f"🎯 معاملات موفق: {tp_c}\n"
        f"🛑 معاملات ناموفق: {sl_c}\n"
        f"{unknown_line}"
        f"📈 نرخ موفقیت: {wr_str}\n"
        f"{_DIVIDER}\n"
        f"{_format_lot_rows(lot_rows)}"
        f"{extra_block}\n"
        f"{_DIVIDER}\n"
        f"💹 آخرین قیمت: {price_str}"
    )


def format_daily_summary(market_price: dict, news: list, symbol: str = "XAU/USD", decimals: int = 2) -> str:
    is_fx = symbol == "EUR/USD" or decimals >= 4
    chg = market_price.get("change_24h", 0.0)
    chg_e = "📈" if chg >= 0 else "📉"
    news_lines = ""
    for i, n in enumerate(news[:5], 1):
        title = _clean_md_text(str(n.get("title", ""))[:65])
        if n.get("tehran_time"):
            imp = "🔴" if n.get("impact") == "High" else "🟡"
            ccy = f"[{n['country']}] " if n.get("country") else ""
            dt_str = f"{n.get('tehran_date', '')} {n.get('tehran_time', '')}".strip()
            meta = f" | Fc: {_clean_md_text(n['forecast'])}" if n.get("forecast") else ""
            news_lines += f"{i}. {imp} {ccy}{title} ({dt_str}{meta})\n"
        elif n.get("link"):
            news_lines += f"{i}. [{title}]({n['link']})\n"
        else:
            news_lines += f"{i}. {title}\n"
    if not news_lines:
        news_lines = "اخبار مهمی یافت نشد\n"

    return (
        f"📊 خلاصه وضعیت بازار | {symbol}\n"
        f"{_DIVIDER}\n"
        f"💹 قیمت: {_format_price(float(market_price['price']), decimals, is_fx)} {chg_e} ({chg:+.2f}%)\n"
        f"{_DIVIDER}\n"
        "📰 اخبار مهم پیش‌رو:\n"
        f"{news_lines}"
        f"{_DIVIDER}\n"
        f"🕒 {_now()}"
    )


def format_lifecycle_event(ev: dict) -> str:
    """Format minimal TP_HIT / SL_HIT / BREAKEVEN_1R alerts."""
    ev_type = ev.get("type", "")
    sig = ev.get("signal", {})
    direction = sig.get("direction", "")
    dir_emoji = "📈" if direction == "BUY" else "📉"
    sig_num = sig.get("signal_num")
    num_label = f"سیگنال #{sig_num}" if sig_num is not None else "سیگنال"
    sym = sig.get("symbol", "XAU/USD")
    sym_label = (
        f"{sym} (استراتژی زن خیانتکار)"
        if "زن خیانتکار" in (sig.get("strategy_name", "") or "")
        else sym
    )
    decimals = int(sig.get("decimals", 5 if sym in ("EUR/USD", "GBP/USD") else 2))
    is_fx = sym in ("EUR/USD", "GBP/USD") or decimals >= 4

    if ev_type == "TP_HIT":
        return (
            f"📊 {num_label} | {sym_label}\n"
            "تارگت خوردیم✅💲"
        )

    if ev_type == "SL_HIT":
        return (
            f"📊 {num_label} | {sym_label}\n"
            "استاپ خورد❌"
        )

    if ev_type == "LIMIT_FILLED":
        e_str = _format_price(float(sig.get("entry", 0.0)), decimals, is_fx)
        return (
            f"📊 {num_label} | {sym_label}\n"
            f"✅ سفارش لیمیت فعال شد (FILLED) روی {e_str}"
        )

    if ev_type == "LIMIT_EXPIRED":
        return (
            f"📊 {num_label} | {sym_label}\n"
            "⌛ سفارش لیمیت بدون پرشدن منقضی شد (لغو کنید)"
        )

    if ev_type == "TIME_EXIT":
        ex_str = _format_price(float(sig.get("exit_price", sig.get("entry", 0.0))), decimals, is_fx)
        return (
            f"📊 {num_label} | {sym_label}\n"
            f"⏱ خروج پایان روز معامله (23:55 تهران) روی {ex_str}"
        )

    entry = float(sig.get("entry", 0.0))
    tp = float(sig.get("take_profit", 0.0))
    e_str = _format_price(entry, decimals, is_fx)
    tp_str = _format_price(tp, decimals, is_fx)
    time_str = sig.get("timestamp_tehran") if (sig_num is None and sig.get("timestamp_tehran")) else _now()

    return (
        "🛡️ هشدار ریسک‌فری | +1R\n"
        f"{_DIVIDER}\n"
        f"📊 {num_label} | {sym_label}\n"
        f"{dir_emoji} موقعیت: {direction}\n"
        f"💰 نقطه ورود: {e_str}\n"
        f"🎯 تارگت: {tp_str}\n"
        "⚠️ اقدام لازم:\n"
        "استاپ لاس را به نقطه ورود منتقل کنید (Break Even).\n"
        f"🕒 {time_str}"
    )


def format_weekly_report(
    stats: dict,
    extra_sections: Optional[List[Tuple[str, dict]]] = None,
) -> str:
    """Format minimal weekly signal outcome summary & 0.01/0.02/0.03 lot dollar PnL."""
    sym = stats.get("symbol", "EUR/USD")
    date_range = stats.get("date_range_label") or f"{stats.get('start_tehran', '--')} - {stats.get('end_tehran', '--')}"
    extra_block = "".join(
        _format_extra_report_section(sec_title, sec_stats, "در این هفته معامله‌ای ثبت نشد.")
        for sec_title, sec_stats in (extra_sections or [])
    )

    total = stats.get("total", 0)
    if total == 0:
        return (
            "📈 گزارش هفتگی عملکرد\n"
            f"{sym} | {date_range}\n"
            f"{_DIVIDER}\n"
            "در این هفته معامله‌ای ثبت نشد."
            f"{extra_block}"
        )

    tp_c = stats.get("tp_count", 0)
    sl_c = stats.get("sl_count", 0)
    unknown_c = stats.get("unknown_count", stats.get("be_count", 0) + stats.get("open_count", 0))
    wr_str = _format_win_rate(float(stats.get("win_rate", 0.0)))
    unknown_line = f"⏳ وضعیت نامعلوم: {unknown_c}\n" if unknown_c > 0 else ""

    return (
        "📈 گزارش هفتگی عملکرد\n"
        f"{sym} | {date_range}\n"
        f"{_DIVIDER}\n"
        "📊 خلاصه عملکرد هفته\n"
        f"کل معاملات: {total}\n"
        f"🎯 معاملات موفق: {tp_c}\n"
        f"🛑 معاملات ناموفق: {sl_c}\n"
        f"{unknown_line}"
        f"📈 نرخ موفقیت: {wr_str}\n"
        f"{_DIVIDER}\n"
        f"{_format_lot_rows(stats.get('lot_breakdown', []))}"
        f"{extra_block}"
    )


def format_startup(symbol: str = "EUR/USD") -> str:
    return (
        "🚀 ربات سیگنال فعال شد\n"
        f"{_DIVIDER}\n"
        f"💱 نماد فعال: {symbol}\n"
        "⏰ رصد خودکار: ۱۰:۰۰ تا ۰۰:۰۰ (هر ۵ دقیقه)"
    )


def format_no_signal(reason: str = "") -> str | None:
    return None


def format_ai_signal(rec: dict, market_price: dict) -> str:
    """Telegram message for the Gemini Price-Action TEST engine (clearly labeled)."""
    sym = rec.get("symbol", "")
    dec = int(rec.get("decimals", 5))
    is_fx = dec >= 4
    is_buy = rec.get("direction") == "BUY"
    entry = float(rec["entry"])
    sl = float(rec["stop_loss"])
    tp = float(rec["take_profit"])
    unit = float(rec.get("unit") or (0.0001 if is_fx else 1.0))
    sl_units = abs(entry - sl) / unit if unit else 0.0
    # $ risk at the team's fixed lots: FX 1 lot = $10/pip; BTC 1 lot = $1 per $1 move
    usd_per_unit_lot = 10.0 if is_fx else 1.0
    risk_rows = " | ".join(
        f"{lot:.2f}: {_format_signed_usd(-abs(sl_units * lot * usd_per_unit_lot))[1:]}"
        for lot in (0.01, 0.03, 0.05)
    )
    dir_text = "BUY | خرید" if is_buy else "SELL | فروش"
    reason = _clean_md_text(rec.get("reason", ""))
    ai_prov = str(rec.get("ai_provider") or "").lower()
    ai_model = _clean_md_text(rec.get("ai_model") or "")
    header = (
        f"🧪 تحلیل تستی کلادفلر ({ai_model or 'Workers AI'})"
        if ai_prov == "cloudflare"
        else "🧪 تحلیل تستی گوگل (AI Price Action)"
    )
    return (
        f"{header}\n"
        f"{_DIVIDER}\n"
        f"💱 نماد: {sym} | سیگنال #{rec.get('signal_num')}\n"
        f"{'📈' if is_buy else '📉'} جهت: {dir_text}\n"
        f"💰 قیمت لحظه‌ای: {_format_price(float(market_price['price']), dec, is_fx)}\n"
        f"🎯 ورود: {_format_price(entry, dec, is_fx)}\n"
        f"🛑 استاپ: {_format_price(sl, dec, is_fx)} ({sl_units:.1f} {'pips' if is_fx else '$'})\n"
        f"🏆 تارگت: {_format_price(tp, dec, is_fx)}\n"
        f"⚖️ ریسک به ریوارد: 1 : {float(rec.get('rr_ratio', 0)):.1f} | اطمینان AI: {int(rec.get('confidence', 0))}٪\n"
        f"💵 ریسک تقریبی در لات‌های شما: {risk_rows}\n"
        + (f"📝 دلیل AI: {reason}\n" if reason else "")
        + f"🕒 {_now()}"
    )
