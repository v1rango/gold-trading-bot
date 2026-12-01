"""
Telegram message formatter — Gold trading signals (Persian).
"""
from datetime import datetime
import re
import pytz
from strategies.signals import TradingSignal, Check

TEHRAN_TZ = pytz.timezone("Asia/Tehran")


def _clean_md_text(text: str) -> str:
    """Clean Markdown-sensitive characters so Telegram legacy Markdown links parse reliably."""
    cleaned = str(text or "").replace("[", "(").replace("]", ")")
    return re.sub(r"[*_`]", "", cleaned)


def _now() -> str:
    return datetime.now(TEHRAN_TZ).strftime("%Y/%m/%d  %H:%M")


def _prob_bar(prob: float) -> str:
    """Visual probability bar."""
    filled = round(prob / 10)
    return "█" * filled + "░" * (10 - filled)


def _format_price(val: float, decimals: int = 2, is_fx: bool = False) -> str:
    if is_fx:
        return f"{val:.{decimals}f}"
    return f"${val:,.{decimals}f}"


def format_signal(sig: TradingSignal, market_price: dict, risk_info: dict | None = None) -> str:
    direction = sig.direction
    is_buy    = direction == "BUY"
    sym       = getattr(sig, "symbol", "XAU/USD") or "XAU/USD"
    decimals  = int(getattr(sig, "decimals", 5 if sym == "EUR/USD" else 2))
    is_fx     = sym == "EUR/USD" or decimals >= 4
    asset_fa  = "یورو/دلار (EUR/USD)" if sym == "EUR/USD" else "طلا"

    # Header
    dir_emoji = "🟢" if is_buy else "🔴"
    dir_text  = "خرید (LONG)" if is_buy else "فروش (SHORT)"

    # Price levels
    entry = sig.entry
    tp    = sig.take_profit
    sl    = sig.stop_loss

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

    # R:R label
    rr = sig.rr_ratio
    rr_label = ("🔥 عالی" if rr >= 3.0 else
                "✅ خوب"  if rr >= 2.5 else
                "✅ قابل‌قبول")

    # Win probability
    prob     = sig.win_probability
    prob_bar = _prob_bar(prob)
    prob_label = ("💎 بسیار خوب" if prob >= 72 else
                  "✅ خوب"        if prob >= 65 else
                  "⚠️ متوسط")

    # Checks breakdown (clean compact list)
    checks_text = ""
    for c in sig.checks:
        icon = "✅" if c.passed else "❌"
        checks_text += f"  {icon} *{_clean_md_text(c.name)}:* {_clean_md_text(c.detail)}\n"

    # 24h price info
    chg = market_price.get("change_24h", 0.0)
    chg_e = "📈" if chg >= 0 else "📉"
    src = _clean_md_text(market_price.get("source", sym))

    risk_lines = ""
    if risk_info:
        if risk_info.get("spread") is not None:
            unit = risk_info.get("spread_unit", "pips" if is_fx else "$")
            if unit == "pips":
                risk_lines += f"📏 اسپرد لحظه‌ای: `{risk_info['spread']:.1f} pips`\n"
            else:
                risk_lines += f"📏 اسپرد لحظه‌ای: `${risk_info['spread']:.2f}`\n"
        if risk_info.get("spread_warning"):
            risk_lines += f"{_clean_md_text(risk_info['spread_warning'])}\n"
        if risk_info.get("news_warning"):
            risk_lines += f"{_clean_md_text(risk_info['news_warning'])}\n"

    sig_num = getattr(sig, "signal_num", None)
    num_tag = f" #{sig_num}" if sig_num is not None else ""

    return (
        f"{dir_emoji} *سیگنال {asset_fa}{num_tag} — {dir_text}*\n"
        f"────────────────────\n"
        f"💰 قیمت بازار: `{_format_price(market_price['price'], decimals, is_fx)}`  {chg_e} `{chg:+.2f}%`  ({src})\n\n"
        f"📌 *سطوح معامله:*\n"
        f"  🎯 ورود: `{_format_price(entry, decimals, is_fx)}`\n"
        f"  {'🟩' if is_buy else '🟥'} تارگت: `{_format_price(tp, decimals, is_fx)}`  `({tp_delta_str})`\n"
        f"  🛑 استاپ: `{_format_price(sl, decimals, is_fx)}`  `({sl_delta_str})`\n\n"
        f"📊 *کیفیت ستاپ:*\n"
        f"  📐 R:R `1 : {rr:.1f}` {rr_label}  |  🎲 شانس `{prob:.0f}%` {prob_label}\n"
        f"  `[{prob_bar}]`\n\n"
        f"✅ *تاییدیه‌ها ({sig.confluence}/{sig.total_checks}):*\n"
        f"{checks_text}\n"
        f"⚙️ استراتژی: `{_clean_md_text(sig.strategy_name)}`  |  ⏱ `{sig.timeframe}`\n"
        f"{risk_lines}"
        f"🕐 `{_now()}`\n"
        f"⚠️ _تحلیل آموزشی است، مدیریت سرمایه فراموش نشود_"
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
    is_fx = symbol == "EUR/USD" or decimals >= 4
    asset_fa = "یورو/دلار (EUR/USD)" if symbol == "EUR/USD" else "طلا"
    src = _clean_md_text(market_price.get("source", symbol))
    bid_ask = ""
    if "bid" in market_price and "ask" in market_price:
        b = _format_price(float(market_price["bid"]), decimals, is_fx)
        a = _format_price(float(market_price["ask"]), decimals, is_fx)
        bid_ask = f"\n  • Bid: `{b}`  |  Ask: `{a}`"
    bias_line = f"🧭 *روند کلان:* {_clean_md_text(htf_bias)}\n" if htf_bias else ""
    return (
        f"🔍 *گزارش لحظه‌ای {asset_fa}*\n"
        f"────────────────────\n"
        f"💰 *قیمت:* `{_format_price(float(market_price['price']), decimals, is_fx)}`  ({src}){bid_ask}\n"
        f"{bias_line}"
        f"📈 *قدرت روند:* ADX `{curr_1h['adx']:.1f}`  |  RSI `{curr_1h['rsi']:.1f}`\n"
        f"📊 *وضعیت موتور:* `{_clean_md_text(reason)}`\n"
        f"────────────────────\n"
        f"ℹ️ _{_clean_md_text(engine_note)}_\n"
        f"🕐 `{_now()}`"
    )


def format_wakeup_message(
    market_price: dict,
    curr_1h,
    htf_bias: str = "",
    symbol: str = "XAU/USD",
    decimals: int = 2,
) -> str:
    """Morning wakeup message."""
    is_fx = symbol == "EUR/USD" or decimals >= 4
    asset_fa = "یورو/دلار (EUR/USD)" if symbol == "EUR/USD" else "طلا"
    chg = market_price.get("change_24h", 0.0)
    chg_e = "📈" if chg >= 0 else "📉"
    src = _clean_md_text(market_price.get("source", "OANDA:EURUSD" if is_fx else "OANDA:XAUUSD"))
    bias_line = f"🧭 *جهت بازار:* {_clean_md_text(htf_bias)}\n" if htf_bias else ""
    schedule_txt = (
        "🤖 تا پایان سشن نیویورک هر ۵ دقیقه بازار را با ۲ موتور تاییدشده (30M + 5M) رصد می‌کنم."
        if is_fx
        else "🤖 تا ساعت ۰۰:۰۰ بامداد هر ۵ دقیقه بازار رو با موتورهای 5M/15M/30M/1H اسکن می‌کنم."
    )
    return (
        f"☀️ *شروع روز معاملاتی — {asset_fa}*\n"
        f"────────────────────\n"
        f"💰 قیمت شروع: `{_format_price(float(market_price['price']), decimals, is_fx)}`  {chg_e} `{chg:+.2f}%`  ({src})\n"
        f"{bias_line}"
        f"📈 ADX: `{curr_1h['adx']:.1f}`  |  ⚡ RSI: `{curr_1h['rsi']:.1f}`\n"
        f"────────────────────\n"
        f"{schedule_txt}\n"
        f"🕐 `{_now()}`"
    )


def format_sleep_message(market_price: dict, symbol: str = "XAU/USD", decimals: int = 2) -> str:
    """Goodnight message at end of session."""
    is_fx = symbol == "EUR/USD" or decimals >= 4
    asset_fa = "یورو/دلار" if symbol == "EUR/USD" else "طلا"
    chg = market_price.get("change_24h", 0.0)
    chg_e = "📈" if chg >= 0 else "📉"
    src = _clean_md_text(market_price.get("source", "OANDA:EURUSD" if is_fx else "OANDA:XAUUSD"))
    return (
        f"😴 *پایان روز معاملاتی — {asset_fa}*\n"
        f"────────────────────\n"
        f"💰 آخرین قیمت: `{_format_price(float(market_price['price']), decimals, is_fx)}`  {chg_e} `{chg:+.2f}%`  ({src})\n"
        f"🌙 رصد خودکار تا شروع سشن بعدی متوقف شد. شب بخیر!\n"
        f"🕐 `{_now()}`"
    )


def format_daily_summary(market_price: dict, news: list, symbol: str = "XAU/USD", decimals: int = 2) -> str:
    is_fx = symbol == "EUR/USD" or decimals >= 4
    asset_title = "EUR/USD" if is_fx else "Gold (XAU/USD)"
    asset_fa = "یورو/دلار" if is_fx else "طلا"
    asset_icon = "💶" if is_fx else "🥇"
    chg = market_price.get("change_24h", 0.0)
    chg_e = "📈" if chg >= 0 else "📉"
    news_lines = ""
    for i, n in enumerate(news[:5], 1):
        title = _clean_md_text(str(n.get("title", ""))[:65])
        if n.get("tehran_time"):
            imp = "🔴" if n.get("impact") == "High" else "🟡"
            ccy = f"[{n['country']}] " if n.get("country") else ""
            dt_str = f"{n.get('tehran_date', '')} {n.get('tehran_time', '')}".strip()
            meta = f" | Fc:{_clean_md_text(n['forecast'])}" if n.get("forecast") else ""
            news_lines += f"  {i}. {imp} {ccy}*{title}* (`{dt_str}`{meta})\n"
        elif n.get("link"):
            news_lines += f"  {i}. [{title}]({n['link']})\n"
        else:
            news_lines += f"  {i}. {title}\n"
    if not news_lines:
        news_lines = "  اخبار مهمی یافت نشد\n"

    return (
        f"📊 *خلاصه بازار — {asset_fa}*\n"
        f"────────────────────\n"
        f"{asset_icon} *{asset_title}*  |  💰 `{_format_price(float(market_price['price']), decimals, is_fx)}`  {chg_e} `{chg:+.2f}%`\n\n"
        f"📰 *اخبار مهم پیش‌رو:*\n"
        f"{news_lines}"
        f"────────────────────\n"
        f"⏰ اسکن هر ۵ دقیقه در سشن‌های فعال  |  🕐 `{_now()}`"
    )


def _lot_usd_line(pips: float, is_fx: bool) -> str:
    usd_per_pip_per_lot = 10.0 if is_fx else 100.0
    parts = [
        f"`{lot:.2f}`: `+${pips * lot * usd_per_pip_per_lot:.2f}`"
        for lot in (0.01, 0.02, 0.03)
    ]
    return "  • " + "  |  ".join(parts)


def format_lifecycle_event(ev: dict) -> str:
    """Format TP_HIT / SL_HIT / BREAKEVEN_1R follow-up alerts with MFE/MAE & lot USD info."""
    ev_type = ev.get("type", "")
    sig = ev.get("signal", {})
    direction = sig.get("direction", "")
    dir_fa = "خرید (BUY)" if direction == "BUY" else "فروش (SELL)"
    strat = _clean_md_text(sig.get("strategy_name", ""))
    sig_num = sig.get("signal_num")
    num_label = f"سیگنال #{sig_num}" if sig_num is not None else "سیگنال"
    sym = sig.get("symbol", "XAU/USD")
    decimals = int(sig.get("decimals", 5 if sym == "EUR/USD" else 2))
    is_fx = sym == "EUR/USD" or decimals >= 4
    pip_size = 0.0001 if is_fx else 1.0
    unit_lbl = "pips" if is_fx else "$"
    ts_line = (
        f"📅 زمان: `{sig['timestamp_tehran']}`\n"
        if sig_num is None and sig.get("timestamp_tehran")
        else ""
    )
    entry = float(sig.get("entry", 0.0))
    sl = float(sig.get("stop_loss", 0.0))
    tp = float(sig.get("take_profit", 0.0))
    rr = float(sig.get("rr_ratio", 0.0))

    e_str = _format_price(entry, decimals, is_fx)
    sl_str = _format_price(sl, decimals, is_fx)
    tp_str = _format_price(tp, decimals, is_fx)

    max_pips = sig.get("max_profit_pips")
    max_r = sig.get("max_profit_r")
    dd_pips = sig.get("max_dd_pips")
    dd_r = sig.get("max_dd_r")

    if ev_type == "TP_HIT":
        tp_pips = abs(tp - entry) / pip_size
        lot_block = (
            f"\n💵 *سود تارگت (`+{tp_pips:.1f} {unit_lbl}`):*\n"
            f"{_lot_usd_line(tp_pips, is_fx)}\n"
        )
        mae_line = (
            f"📉 بیشترین افت قبل از تارگت: `-{float(dd_pips):.1f} {unit_lbl}` (`-{float(dd_r or 0):.2f}R`)\n"
            if dd_pips is not None
            else ""
        )
        return (
            f"🎯 *تارگت {num_label} تاچ شد!* (`{dir_fa}`)\n"
            f"────────────────────\n"
            f"{ts_line}"
            f"⚙️ استراتژی: `{strat}`\n"
            f"💰 ورود: `{e_str}` ➔ 🟩 تارگت: `{tp_str}` (`1:{rr:.1f}`)\n"
            f"{lot_block}"
            f"{mae_line}"
            f"🕐 `{_now()}`"
        )
    if ev_type == "SL_HIT":
        sl_pips = abs(entry - sl) / pip_size
        mfe_block = ""
        if max_pips is not None:
            mp = float(max_pips)
            mr = float(max_r or 0.0)
            if mp > 0:
                mfe_block = (
                    f"\n📊 *بیشترین سود قبل از استاپ:* `+{mp:.1f} {unit_lbl}` (`+{mr:.2f}R`)\n"
                    f"💵 معادل سود لات قبل برگشت:\n"
                    f"{_lot_usd_line(mp, is_fx)}\n"
                )
            else:
                mfe_block = f"\n📊 *بیشترین سود قبل از استاپ:* `0.0 {unit_lbl}` _(مستقیم به سمت استاپ رفت)_\n"
        return (
            f"🛑 *استاپ {num_label} تاچ شد* (`{dir_fa}`)\n"
            f"────────────────────\n"
            f"{ts_line}"
            f"⚙️ استراتژی: `{strat}`\n"
            f"💰 ورود: `{e_str}` ➔ 🛑 استاپ: `{sl_str}` (`-{sl_pips:.1f} {unit_lbl}`)\n"
            f"{mfe_block}"
            f"🕐 `{_now()}`"
        )
    return (
        f"🛡️ *ریسک‌فری (+1R) — {num_label}* (`{dir_fa}`)\n"
        f"────────────────────\n"
        f"{ts_line}"
        f"⚙️ استراتژی: `{strat}`\n"
        f"💰 ورود: `{e_str}`  |  🟩 تارگت: `{tp_str}`\n"
        f"💡 قیمت به سود 1R رسید؛ استاپ را روی نقطه ورود بگذارید.\n"
        f"🕐 `{_now()}`"
    )


def format_weekly_report(stats: dict) -> str:
    """Format end-of-week signal outcome summary & 0.01/0.02/0.03 lot dollar PnL."""
    sym = stats.get("symbol", "EUR/USD")
    is_fx = sym == "EUR/USD"
    asset_fa = "یورو/دلار (EUR/USD)" if is_fx else "طلا (XAU/USD)"
    unit_lbl = "pips" if is_fx else "$"

    total = stats.get("total", 0)
    if total == 0:
        return (
            f"📈 *گزارش هفتگی عملکرد — {asset_fa}*\n"
            f"📅 بازه: `{stats.get('start_tehran', '--')}` تا `{stats.get('end_tehran', '--')}`\n"
            f"────────────────────\n"
            f"ℹ️ در این هفته هنوز سیگنالی ثبت نشده است.\n"
            f"🕐 `{_now()}`"
        )

    tp_c = stats.get("tp_count", 0)
    sl_c = stats.get("sl_count", 0)
    be_c = stats.get("be_count", 0)
    open_c = stats.get("open_count", 0)
    wr = stats.get("win_rate", 0.0)
    net_pips = stats.get("net_pips", 0.0)
    net_r = stats.get("net_r", 0.0)

    be_note = f"  |  🛡️ ریسک‌فری: `{be_c}`" if be_c else ""
    open_note = f"  |  ⏳ باز: `{open_c}`" if open_c else ""

    lot_lines = ""
    for row in stats.get("lot_breakdown", []):
        lot = row["lot"]
        p_usd = row["profit_usd"]
        l_usd = row["loss_usd"]
        n_usd = row["net_usd"]
        emoji = "🟢" if n_usd > 0 else ("🔴" if n_usd < 0 else "⚪")
        lot_lines += (
            f"  {emoji} *لات `{lot:.2f}`:* "
            f"سود `+${p_usd:.2f}` | ضرر `-${l_usd:.2f}` ➔ *خالص `{n_usd:+.2f}$`*\n"
        )

    raw_line = ""
    if be_c > 0:
        raw_line = (
            f"\n📌 _نتیجه خام بدون ریسک‌فری: "
            f"{stats.get('raw_tp_count', 0)} تارگت / {stats.get('raw_sl_count', 0)} استاپ_"
        )

    mfe_line = ""
    if stats.get("avg_sl_mfe_pips") is not None:
        mfe_line = (
            f"\n🔍 _میانگین بیشترین سود استاپ‌ها قبل برگشت: "
            f"+{stats['avg_sl_mfe_pips']:.1f} {unit_lbl} (حداکثر +{stats['max_sl_mfe_pips']:.1f})_"
        )

    return (
        f"📈 *گزارش هفتگی سیگنال‌ها — {asset_fa}*\n"
        f"📅 `{stats.get('start_tehran', '--')}` تا `{stats.get('end_tehran', '--')}` (`{stats.get('week_key', '')}`)\n"
        f"────────────────────\n"
        f"📊 *خلاصه معاملات ({total} سیگنال):*\n"
        f"  🎯 تارگت: `{tp_c}`  |  🛑 استاپ: `{sl_c}`{be_note}{open_note}\n"
        f"  🏆 وین‌ریت: `{wr:.1f}%`  |  📐 خالص: `{net_pips:+.1f} {unit_lbl}` (`{net_r:+.2f}R`)\n\n"
        f"💵 *شبیه‌سازی سود و ضرر دلاری (با ریسک‌فری در 1R):*\n"
        f"{lot_lines}"
        f"{raw_line}"
        f"{mfe_line}\n"
        f"────────────────────\n"
        f"🕐 `{_now()}`"
    )


def format_startup(symbol: str = "EUR/USD") -> str:
    if symbol == "EUR/USD":
        return (
            "🚀 *ربات سیگنال یورو/دلار (EUR/USD) فعال شد!*\n"
            "────────────────────\n"
            "✅ دیتای زنده (OANDA:EURUSD) و فیلتر خبر/اسپرد متصل است\n"
            "💶 *دارایی فعال:* `EUR/USD` _(طلا خاموش است)_\n\n"
            "🎯 *موتورهای فعال:*\n"
            "  • شکست رنج آسیا (30M) — `R:R 1:1.6`\n"
            "  • پولبک روند + VWAP/EMA20 (5M) — `R:R 1:1.5`\n\n"
            "🔒 *مدیریت ریسک:*\n"
            "  • کول‌داون ۳۰ دقیقه‌ای هم‌جهت\n"
            "  • بلک‌اوت ۳۰ دقیقه‌ای اخبار مهم EUR/USD\n"
            "  • فیلتر اسپرد بالای 2.5 پیپ\n"
            "  • گزارش سود/ضرر هفتگی هر جمعه شب\n\n"
            "⚠️ _تحلیل آموزشی است_"
        )
    return (
        "🚀 *ربات پیشرفته طلا فعال شد!*\n"
        "────────────────────\n"
        "✅ دیتای زنده Spot (OANDA:XAUUSD): متصل\n"
        "🥇 *دارایی تحت نظر: طلا (XAU/USD)*\n"
        "⏰ ۱۰:۰۰ صبح تا ۰۰:۰۰ شب — اسکن هر ۵ دقیقه\n"
        "⚠️ _سیگنال‌ها برای آموزش هستند_"
    )


def format_no_signal(reason: str = "") -> str | None:
    # Silent — don't spam when no signal
    return None
