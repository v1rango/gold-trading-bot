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

    # Checks breakdown
    checks_text = ""
    for c in sig.checks:
        icon = "✅" if c.passed else "❌"
        checks_text += f"  {icon} *{c.name}:* {c.detail}\n"

    # 24h price info
    chg = market_price.get("change_24h", 0.0)
    chg_e = "📈" if chg >= 0 else "📉"
    src = market_price.get("source", sym)

    risk_lines = ""
    if risk_info:
        if risk_info.get("spread") is not None:
            unit = risk_info.get("spread_unit", "pips" if is_fx else "$")
            if unit == "pips":
                risk_lines += f"📏 اسپرد لحظه‌ای: `{risk_info['spread']:.1f} pips`\n"
            else:
                risk_lines += f"📏 اسپرد لحظه‌ای: `${risk_info['spread']:.2f}`\n"
        if risk_info.get("spread_warning"):
            risk_lines += f"{risk_info['spread_warning']}\n"
        if risk_info.get("news_warning"):
            risk_lines += f"{risk_info['news_warning']}\n"

    sig_num = getattr(sig, "signal_num", None)
    num_tag = f" #{sig_num}" if sig_num is not None else ""

    return (
        f"{dir_emoji} *سیگنال {asset_fa}{num_tag} — {dir_text}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 قیمت لحظه‌ای: `{_format_price(market_price['price'], decimals, is_fx)}`  {chg_e} `{chg:+.2f}%`\n"
        f"📡 منبع دقیق: `{src}`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 نقطه ورود:   `{_format_price(entry, decimals, is_fx)}`\n"
        f"{'🟩' if is_buy else '🟥'} حد سود:       `{_format_price(tp, decimals, is_fx)}`  `({tp_delta_str})`\n"
        f"🛑 حد ضرر:      `{_format_price(sl, decimals, is_fx)}`  `({sl_delta_str})`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📐 ریسک به ریوارد:  `1 : {rr:.1f}`  {rr_label}\n"
        f"🎲 احتمال موفقیت:  `{prob:.0f}%`  {prob_label}\n"
        f"    `[{prob_bar}]`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📋 *تأیید استراتژی‌ها ({sig.confluence}/{sig.total_checks}):*\n"
        f"{checks_text}"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⚙️ استراتژی: `{sig.strategy_name}`\n"
        f"⏱ تایم‌فریم: `{sig.timeframe}`\n"
        f"{risk_lines}"
        f"🕐 `{_now()}`\n"
        f"⚠️ _این سیگنال برای آموزش است، نه توصیه مالی_"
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
    src = market_price.get("source", symbol)
    bid_ask = ""
    if "bid" in market_price and "ask" in market_price:
        b = _format_price(float(market_price["bid"]), decimals, is_fx)
        a = _format_price(float(market_price["ask"]), decimals, is_fx)
        bid_ask = f" (Bid: `{b}` | Ask: `{a}`)"
    bias_line = f"🧭 {htf_bias}\n" if htf_bias else ""
    return (
        f"🔍 *گزارش اسکن دستی {asset_fa}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 قیمت لحظه‌ای: `{_format_price(float(market_price['price']), decimals, is_fx)}`{bid_ask}\n"
        f"📡 منبع: `{src}`\n"
        f"{bias_line}"
        f"📊 وضعیت: `{reason}`\n"
        f"📈 شاخص روند (ADX): `{curr_1h['adx']:.1f}` | ⚡ RSI: `{curr_1h['rsi']:.1f}`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"ℹ️ _{engine_note}_\n"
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
    src = market_price.get("source", "OANDA:EURUSD" if is_fx else "OANDA:XAUUSD")
    bias_line = f"🧭 {htf_bias}\n" if htf_bias else ""
    schedule_txt = (
        "🤖 در سشن‌های لندن و نیویورک (۰۷:۰۰ تا ۱۶:۰۰ UTC) هر ۵ دقیقه بازار را با ۲ موتور تاییدشده 30M/5M اسکن می‌کنم."
        if is_fx
        else "🤖 تا ساعت ۰۰:۰۰ بامداد هر ۵ دقیقه بازار رو با موتورهای 5M/15M/30M/1H اسکن می‌کنم."
    )
    return (
        f"☀️ *سلام! بیدار شدم — شروع رصد امروز {asset_fa}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 قیمت شروع روز: `{_format_price(float(market_price['price']), decimals, is_fx)}`  {chg_e} `{chg:+.2f}%`\n"
        f"📡 منبع: `{src}`\n"
        f"{bias_line}"
        f"📈 ADX فعلی: `{curr_1h['adx']:.1f}` | ⚡ RSI: `{curr_1h['rsi']:.1f}`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{schedule_txt}\n"
        f"🕐 `{_now()}`"
    )


def format_sleep_message(market_price: dict, symbol: str = "XAU/USD", decimals: int = 2) -> str:
    """Goodnight message at end of session."""
    is_fx = symbol == "EUR/USD" or decimals >= 4
    asset_fa = "یورو/دلار" if symbol == "EUR/USD" else "طلا"
    chg = market_price.get("change_24h", 0.0)
    chg_e = "📈" if chg >= 0 else "📉"
    src = market_price.get("source", "OANDA:EURUSD" if is_fx else "OANDA:XAUUSD")
    return (
        f"😴 *پایان روز معاملاتی — رصد متوقف شد!*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 آخرین قیمت {asset_fa}: `{_format_price(float(market_price['price']), decimals, is_fx)}`  {chg_e} `{chg:+.2f}%`\n"
        f"📡 منبع: `{src}`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🌙 رصد خودکار تا فردا صبح متوقف می‌شه.\n"
        f"☀️ فردا صبح دوباره بیدار می‌شم. شب بخیر!\n"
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
            meta = f" | Fc:{n['forecast']}" if n.get("forecast") else ""
            news_lines += f"  {i}. {imp} {ccy}*{title}* (`{dt_str}`{meta})\n"
        elif n.get("link"):
            news_lines += f"  {i}. [{title}]({n['link']})\n"
        else:
            news_lines += f"  {i}. {title}\n"
    if not news_lines:
        news_lines = "  اخبار مهمی یافت نشد\n"

    return (
        f"📊 *خلاصه روزانه — {asset_fa}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{asset_icon} *{asset_title}*\n"
        f"💰 قیمت: `{_format_price(float(market_price['price']), decimals, is_fx)}`\n"
        f"{chg_e} تغییر: `{chg:+.2f}%`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📰 *اخبار و رویدادهای مهم یورو/دلار:*\n"
        f"{news_lines}"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⏰ اسکن هر ۵ دقیقه در سشن‌های فعال\n"
        f"🕐 `{_now()}`"
    )


def format_lifecycle_event(ev: dict) -> str:
    """Format TP_HIT / SL_HIT / BREAKEVEN_1R follow-up alerts for previously emitted signals."""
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
    ts_line = (
        f"📅 زمان سیگنال: `{sig['timestamp_tehran']}`\n"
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

    if ev_type == "TP_HIT":
        return (
            f"🎯 *تارگت {num_label} تاچ شد!* (`{dir_fa}`)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{ts_line}"
            f"⚙️ استراتژی: `{strat}`\n"
            f"🎯 ورود: `{e_str}` ➔ 🟩 تارگت: `{tp_str}` (`1:{rr:.1f}`)\n"
            f"🕐 `{_now()}`"
        )
    if ev_type == "SL_HIT":
        return (
            f"🛑 *استاپ {num_label} تاچ شد* (`{dir_fa}`)\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{ts_line}"
            f"⚙️ استراتژی: `{strat}`\n"
            f"🎯 ورود: `{e_str}` ➔ 🛑 استاپ: `{sl_str}`\n"
            f"🕐 `{_now()}`"
        )
    return (
        f"🛡️ *رسیدن به 1R — {num_label} (پیشنهاد ریسک‌فری)* (`{dir_fa}`)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{ts_line}"
        f"⚙️ استراتژی: `{strat}`\n"
        f"🎯 ورود: `{e_str}` | 🟩 تارگت: `{tp_str}`\n"
        f"💡 قیمت به سود +1R رسید؛ می‌توانید استاپ را روی نقطه ورود بگذارید.\n"
        f"🕐 `{_now()}`"
    )


def format_startup(symbol: str = "EUR/USD") -> str:
    if symbol == "EUR/USD":
        return (
            "🚀 *ربات سیگنال یورو/دلار (EUR/USD) فعال شد!*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "✅ دیتای زنده Spot (OANDA:EURUSD): متصل\n"
            "✅ فیلتر خبرهای مهم EUR/USD و اسپرد: فعال (مسدودکننده)\n\n"
            "💶 *دارایی تحت نظر: EUR/USD* _(طلا فعلاً غیرفعال است)_\n\n"
            "⏰ *ساعت فعالیت:* ۰۷:۰۰ تا ۱۶:۰۰ UTC (سشن لندن و نیویورک)\n"
            "🔄 *اسکن:* هر ۵ دقیقه\n\n"
            "🎯 *۲ موتور هم‌راستا با روند H1 و VWAP:*\n"
            "  • شکست رنج آسیا (30M) — R:R 1:1.6\n"
            "  • پولبک روند + VWAP/EMA20 (5M) — R:R 1:1.5\n\n"
            "🔒 *مدیریت ریسک:*\n"
            "  • کول‌داون ۳۰ دقیقه‌ای در هر جهت\n"
            "  • بلک‌اوت ۳۰ دقیقه‌ای قبل و بعد از اخبار High\n"
            "  • فیلتر حداکثر اسپرد 1.2 پیپ\n\n"
            "⚠️ _سیگنال‌ها برای آموزش هستند_"
        )
    return (
        "🚀 *ربات پیشرفته طلا (نسخه ۴ تایم‌فریم) فعال شد!*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ دیتای زنده Spot (OANDA:XAUUSD): متصل\n"
        "✅ موتورهای تحلیلی: آماده\n\n"
        "🥇 *دارایی تحت نظر: طلا (XAU/USD)*\n\n"
        "⏰ *ساعت فعالیت:* ۱۰:۰۰ صبح تا ۰۰:۰۰ شب\n"
        "🔄 *اسکن:* هر ۵ دقیقه\n\n"
        "🎯 *۴ موتور هم‌راستا با روند کلان 4H+1H:*\n"
        "  • همگرایی جامع (1H) — R:R ≥ 2.0\n"
        "  • پولبک دقیق (30M) — StochRSI / RSI7\n"
        "  • اسنایپر (15M) — BB / Stoch / ۳ کندلی / RSI7\n"
        "  • اسکالپ دقیق (5M) — کنترل دریفت زنده\n\n"
        "🔒 *مدیریت ریسک:*\n"
        "  • کول‌داون ۲ ساعته در هر جهت (ضد تکرار)\n"
        "  • استاپ داینامیک ATR\n\n"
        "⚠️ _سیگنال‌ها برای آموزش هستند_"
    )


def format_no_signal(reason: str = "") -> str | None:
    # Silent — don't spam when no signal
    return None
