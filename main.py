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
    ENABLE_GBPUSD_SIGNALS,
    ENABLE_GOLD_MOM15_SIGNALS,
    ENABLE_GOLD_PB_SIGNALS,
    ENABLE_GOLD_SIGNALS,
    ENABLE_GOLD_SR_FLIP_SIGNALS,
    EURUSD_DECIMALS,
    EURUSD_STATE_FILE,
    GBPUSD_STRATEGY_NAME,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_IDS,
    validate_telegram_config,
)
from data.eurusd import get_eurusd_5m, get_eurusd_price
from data.gbpusd import get_gbpusd_5m
from data.gold import get_gold_5m, get_gold_price
from data.news import fetch_news
from strategies.multi_engine import load_state, save_state
from strategies.scan_runner import (
    run_ai_scan,
    run_btc_sweep_scan,
    run_eurusd_scan,
    run_gbpusd_scan,
    run_gold_pb_scan,
    run_gold_scan,
)
from strategies.weekly_report import (
    generate_live_daily_stats,
    generate_live_weekly_stats,
    get_session_window_utc,
)
from bot.telegram_bot import TelegramBot, TokenRedactingFilter, redact_secrets
from bot.formatter import (
    format_daily_summary, format_startup,
    format_sleep_message, format_weekly_report,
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
        if ENABLE_GBPUSD_SIGNALS:
            try:
                run_gbpusd_scan(
                    bot,
                    is_manual=is_manual,
                    target_chat_id=target_chat_id,
                    notify_manual_status=False,
                )
            except Exception as gbp_exc:
                logger.warning(f"GBP/USD scan warning (non-fatal): {gbp_exc}")
        try:
            run_ai_scan(bot, is_manual=is_manual, target_chat_id=target_chat_id)
        except Exception as ai_exc:
            logger.warning(f"AI Price-Action scan warning (non-fatal): {ai_exc}")
        try:
            run_btc_sweep_scan(bot, is_manual=is_manual, target_chat_id=target_chat_id)
        except Exception as btc_exc:
            logger.warning(f"BTC sweep scan warning (non-fatal): {btc_exc}")
        if ENABLE_GOLD_PB_SIGNALS or ENABLE_GOLD_SR_FLIP_SIGNALS or ENABLE_GOLD_MOM15_SIGNALS:
            try:
                run_gold_pb_scan(bot, is_manual=is_manual, target_chat_id=target_chat_id)
            except Exception as xau_exc:
                logger.warning(f"Gold PB scan warning (non-fatal): {xau_exc}")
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


def send_sleep() -> None:
    try:
        assert bot is not None
        is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
        sym = "EUR/USD" if is_fx else "XAU/USD"
        state_path = EURUSD_STATE_FILE if is_fx else None
        state = load_state(state_path) if state_path else load_state()
        _, _, session_key, session_label = get_session_window_utc()
        if state.get("last_sleep_session") == session_key:
            logger.info("Sleep message already sent for this trading session; skipping.")
            return

        price = get_eurusd_price() if is_fx else get_gold_price()
        df5m = None
        try:
            df5m = get_eurusd_5m(1500) if is_fx else get_gold_5m(1500)
        except Exception as e:
            logger.warning(f"Could not fetch 5m bars for daily report refresh: {e}")

        stats = generate_live_daily_stats(symbol=sym, df5m=df5m)
        extra_sections = []
        if ENABLE_GBPUSD_SIGNALS:
            try:
                gbp_df5m = get_gbpusd_5m(1500)
            except Exception as e:
                gbp_df5m = None
                logger.warning(f"Could not fetch GBP/USD 5m bars for daily report refresh: {e}")
            try:
                gbp_daily = generate_live_daily_stats(symbol="GBP/USD", df5m=gbp_df5m)
                extra_sections.append((f"{GBPUSD_STRATEGY_NAME} (GBP/USD)", gbp_daily))
            except Exception as e:
                logger.warning(f"GBP/USD daily stats error: {e}")

        msg = format_sleep_message(
            price,
            symbol=sym,
            decimals=EURUSD_DECIMALS if is_fx else 2,
            stats=stats,
            session_date_label=session_label,
            extra_sections=extra_sections or None,
        )
        if bot.send_message(msg, reply_markup=bot.get_main_keyboard()):
            state["last_sleep_session"] = session_key
            state["last_sleep_date"] = session_key
            if state_path:
                save_state(state, state_path)
            else:
                save_state(state)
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
        extra_sections = []
        if ENABLE_GBPUSD_SIGNALS:
            try:
                gbp_df5m = get_gbpusd_5m(1500)
            except Exception as e:
                gbp_df5m = None
                logger.warning(f"Could not fetch GBP/USD 5m bars for weekly report refresh: {e}")
            try:
                gbp_weekly = generate_live_weekly_stats(symbol="GBP/USD", df5m=gbp_df5m)
                extra_sections.append((f"{GBPUSD_STRATEGY_NAME} (GBP/USD)", gbp_weekly))
            except Exception as e:
                logger.warning(f"GBP/USD weekly stats error: {e}")

        bot.send_message(
            format_weekly_report(stats, extra_sections=extra_sections or None),
            reply_markup=bot.get_main_keyboard(),
            chat_id=target_chat_id,
        )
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

    scheduler = setup_scheduler(lambda: scan_market(is_manual=False), None, send_sleep, send_weekly_report)
    logger.info("Scheduler running (every 5 min, 10:00-00:00 Tehran). Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped.")
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    main()
