"""
Gold Trading Bot — Main Entry Point
Monitors XAU/USD (OANDA Spot) across 4H / 1H / 30M / 15M / 5M timeframes.
Active hours: 10:00 AM – 00:00 AM Tehran time (scan every 5 min).
"""
import logging
import sys
import threading

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    handlers=[
        logging.FileHandler("bot.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("main")

from config import (
    ENABLE_EURUSD_SIGNALS,
    ENABLE_GOLD_SIGNALS,
    EURUSD_DECIMALS,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_IDS,
    validate_telegram_config,
)
from data.eurusd import get_eurusd_1h, get_eurusd_5m, get_eurusd_price
from data.gold import get_gold_1h, get_gold_4h, get_gold_5m, get_gold_price
from data.news import fetch_news
from strategies.eurusd_engine import get_eurusd_htf_bias
from strategies.indicators import calculate_indicators
from strategies.multi_engine import get_htf_bias
from strategies.scan_runner import run_eurusd_scan, run_gold_scan
from strategies.weekly_report import generate_live_weekly_stats
from bot.telegram_bot import TelegramBot, TokenRedactingFilter, redact_secrets
from bot.formatter import (
    format_daily_summary, format_startup,
    format_wakeup_message, format_sleep_message, format_weekly_report,
)
from bot.listener import start_listener
from scheduler.runner import setup_scheduler

bot: TelegramBot | None = None


def scan_market(is_manual: bool = False, target_chat_id: str | None = None) -> None:
    logger.info("=" * 55)
    logger.info(f"Market scan started (manual={is_manual}) …")
    try:
        assert bot is not None
        if ENABLE_EURUSD_SIGNALS:
            run_eurusd_scan(bot, is_manual=is_manual, target_chat_id=target_chat_id)
        if ENABLE_GOLD_SIGNALS:
            run_gold_scan(bot, is_manual=is_manual, target_chat_id=target_chat_id)
    except Exception as exc:
        safe_err = redact_secrets(exc, TELEGRAM_BOT_TOKEN)
        logger.error(f"Scan error: {safe_err}", exc_info=True)
        if is_manual and bot is not None:
            bot.send_message(f"⚠️ خطا در اسکن بازار:\n`{safe_err[:200]}`", chat_id=target_chat_id)


def daily_summary(target_chat_id: str | None = None) -> None:
    try:
        assert bot is not None
        is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
        price = get_eurusd_price() if is_fx else get_gold_price()
        news  = fetch_news()
        bot.send_message(
            format_daily_summary(
                price,
                news[:5],
                symbol="EUR/USD" if is_fx else "XAU/USD",
                decimals=EURUSD_DECIMALS if is_fx else 2,
            ),
            chat_id=target_chat_id,
        )
        logger.info("Daily summary sent.")
    except Exception as exc:
        logger.error(f"Daily summary error: {redact_secrets(exc, TELEGRAM_BOT_TOKEN)}", exc_info=True)


def send_wakeup() -> None:
    try:
        assert bot is not None
        is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
        if is_fx:
            df1h = calculate_indicators(get_eurusd_1h())
            price = get_eurusd_price()
            _, htf_bias = get_eurusd_htf_bias(df1h)
            msg = format_wakeup_message(price, df1h.iloc[-1], htf_bias=htf_bias, symbol="EUR/USD", decimals=EURUSD_DECIMALS)
        else:
            df4h = calculate_indicators(get_gold_4h())
            df1h = calculate_indicators(get_gold_1h())
            price = get_gold_price()
            _, htf_bias = get_htf_bias(df4h, df1h)
            msg = format_wakeup_message(price, df1h.iloc[-1], htf_bias=htf_bias)
        bot.send_message(msg, reply_markup=bot.get_main_keyboard())
        logger.info("Wakeup message sent.")
    except Exception as exc:
        logger.error(f"Wakeup error: {redact_secrets(exc, TELEGRAM_BOT_TOKEN)}", exc_info=True)


def send_sleep() -> None:
    try:
        assert bot is not None
        is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
        price = get_eurusd_price() if is_fx else get_gold_price()
        msg = format_sleep_message(price, symbol="EUR/USD" if is_fx else "XAU/USD", decimals=EURUSD_DECIMALS if is_fx else 2)
        bot.send_message(msg, reply_markup=bot.get_main_keyboard())
        logger.info("Sleep message sent.")
    except Exception as exc:
        logger.error(f"Sleep notice error: {redact_secrets(exc, TELEGRAM_BOT_TOKEN)}", exc_info=True)


def send_weekly_report(target_chat_id: str | None = None) -> None:
    try:
        assert bot is not None
        is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
        sym = "EUR/USD" if is_fx else "XAU/USD"
        df5m = get_eurusd_5m(1500) if is_fx else get_gold_5m(1500)
        stats = generate_live_weekly_stats(symbol=sym, df5m=df5m)
        bot.send_message(format_weekly_report(stats), reply_markup=bot.get_main_keyboard(), chat_id=target_chat_id)
        logger.info("Weekly report sent.")
    except Exception as exc:
        logger.error(f"Weekly report error: {redact_secrets(exc, TELEGRAM_BOT_TOKEN)}", exc_info=True)


def main() -> None:
    global bot
    is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
    logger.info("Starting Trading Bot …")

    token, chat_ids = validate_telegram_config()
    token_filter = TokenRedactingFilter(token)
    for h in logging.getLogger().handlers:
        h.addFilter(token_filter)
    bot = TelegramBot(token, chat_ids)

    if not bot.test_connection():
        logger.critical("Telegram connection failed — check token!")
        sys.exit(1)

    bot.send_message(format_startup("EUR/USD" if is_fx else "XAU/USD"), reply_markup=bot.get_main_keyboard())
    logger.info("Startup message sent with main keyboard.")

    listener_thread = threading.Thread(
        target=start_listener,
        args=(token, chat_ids, scan_market, daily_summary, send_weekly_report),
        daemon=True,
    )
    listener_thread.start()
    logger.info("Telegram interactive listener thread started.")

    scheduler = setup_scheduler(lambda: scan_market(is_manual=False), send_wakeup, send_sleep, send_weekly_report)
    logger.info("Scheduler running (every 5 min, 10:00-00:00 Tehran). Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped.")
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    main()
