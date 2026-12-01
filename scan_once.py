"""
Scan Gold once — executed by GitHub Actions (via cron-job.org or manual trigger).
Supports:
  --auto   : Smart Tehran-clock mode (wakeup 10:00, scan 10:00-23:59, sleep 00:00, skip weekends)
  --manual : Immediate manual scan (always reports status)
  --wakeup : Force wakeup message + scan
  --sleep  : Force goodnight message
"""
import argparse
from datetime import datetime, timezone
import logging
import os
import sys
from typing import Optional
import warnings
warnings.filterwarnings("ignore")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
)
logger = logging.getLogger("scanner")

from config import (
    ENABLE_EURUSD_SIGNALS,
    ENABLE_GOLD_SIGNALS,
    EURUSD_DECIMALS,
    EURUSD_STATE_FILE,
    START_HOUR,
    TIMEZONE,
    validate_telegram_config,
)
from data.eurusd import get_eurusd_5m, get_eurusd_price
from data.gold import get_gold_5m, get_gold_price
from data.dashboard_export import refresh_dashboard_from_cache
from strategies.multi_engine import load_state, save_state
from strategies.scan_runner import run_eurusd_scan, run_gold_scan
from strategies.weekly_report import (
    generate_live_weekly_stats,
    mark_weekly_report_sent,
    should_send_weekly_report,
)
from bot.telegram_bot import TelegramBot, TokenRedactingFilter, redact_secrets
from bot.formatter import format_sleep_message, format_weekly_report


def _set_github_output(key: str, value: str) -> None:
    out_path = os.getenv("GITHUB_OUTPUT")
    if not out_path:
        return
    try:
        with open(out_path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")
    except OSError as e:
        logger.warning(f"Failed to write GITHUB_OUTPUT: {e}")


def should_send_wakeup(state: dict, now: Optional[datetime] = None) -> bool:
    """Return True if wakeup has not yet been sent for today's Tehran date."""
    now = now or datetime.now(TIMEZONE)
    return state.get("last_wakeup_date") != now.strftime("%Y-%m-%d")


def send_sleep_if_needed(
    bot: TelegramBot,
    state: dict,
    now: Optional[datetime] = None,
    state_path: Optional[str] = None,
) -> tuple[bool, bool]:
    """
    Send goodnight message at most once per Tehran date using state file.
    Returns (sent_sleep_msg, should_deploy_dashboard).
    """
    now = now or datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")
    is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
    resolved_state_path = state_path or (EURUSD_STATE_FILE if is_fx else None)

    if state.get("last_sleep_date") == today_str:
        logger.info("Goodnight message already sent today; skipping.")
        changed = False
        try:
            changed = refresh_dashboard_from_cache()
        except Exception:
            pass
        return False, changed

    price = get_eurusd_price() if is_fx else get_gold_price()
    sleep_msg = format_sleep_message(
        price,
        symbol="EUR/USD" if is_fx else "XAU/USD",
        decimals=EURUSD_DECIMALS if is_fx else 2,
    )
    sent = bot.send_message(sleep_msg, reply_markup=bot.get_main_keyboard())
    if sent:
        state["last_sleep_date"] = today_str
        if resolved_state_path:
            save_state(state, resolved_state_path)
        else:
            save_state(state)
        logger.info("Goodnight message sent.")
    changed = sent
    try:
        if refresh_dashboard_from_cache(price):
            changed = True
    except Exception as e:
        logger.warning(f"Dashboard refresh warning: {e}")
    return sent, changed


def send_weekly_report_if_needed(
    bot: TelegramBot,
    state: dict,
    now: Optional[datetime] = None,
    state_path: Optional[str] = None,
    force: bool = False,
) -> bool:
    """Send end-of-week signal & lot-size PnL summary once per ISO week (or when forced)."""
    now = now or datetime.now(TIMEZONE)
    now_utc = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if not force and not should_send_weekly_report(state, now_utc=now_utc):
        logger.info("Weekly report already sent this week; skipping.")
        return False

    is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
    sym = "EUR/USD" if is_fx else "XAU/USD"
    resolved_state_path = state_path or (EURUSD_STATE_FILE if is_fx else None)

    df5m = None
    try:
        df5m = get_eurusd_5m(limit=1500) if is_fx else get_gold_5m(limit=1500)
    except Exception as e:
        logger.warning(f"Could not fetch 5m bars for weekly report refresh: {e}")

    stats = generate_live_weekly_stats(symbol=sym, df5m=df5m, now_utc=now_utc)
    sent = bot.send_message(format_weekly_report(stats), reply_markup=bot.get_main_keyboard())
    if sent:
        mark_weekly_report_sent(state, now_utc=now_utc)
        if resolved_state_path:
            save_state(state, resolved_state_path)
        else:
            save_state(state)
        logger.info(f"Weekly report sent ({stats['week_key']}, total={stats['total']}).")
    return sent


def _run_auto_mode(bot: TelegramBot, now: Optional[datetime] = None) -> bool:
    """Smart Tehran-time handler for external 5-min cron triggers. Returns should_deploy."""
    now = now or datetime.now(TIMEZONE)
    wd = now.weekday()  # Mon=0 .. Fri=4, Sat=5, Sun=6
    is_fx_only = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
    state = load_state(EURUSD_STATE_FILE) if is_fx_only else load_state()

    # 1. End-of-day sleep check (+ Friday end-of-week performance report)
    if is_fx_only:
        # EUR/USD session wraps at 22:30 Tehran (19:00 UTC) Mon-Fri
        if wd in (0, 1, 2, 3, 4) and now.hour == 22 and 30 <= now.minute <= 55:
            _, should_deploy = send_sleep_if_needed(bot, state, now=now, state_path=EURUSD_STATE_FILE)
            if wd == 4:
                if send_weekly_report_if_needed(bot, state, now=now, state_path=EURUSD_STATE_FILE):
                    should_deploy = True
            return should_deploy
    elif now.hour == 0 and now.minute <= 25 and wd in (1, 2, 3, 4, 5):
        _, should_deploy = send_sleep_if_needed(bot, state, now=now)
        if wd == 5:
            if send_weekly_report_if_needed(bot, state, now=now):
                should_deploy = True
        return should_deploy

    # 2. Skip weekends (Sat/Sun) and off-hours
    if wd in (5, 6) or now.hour < START_HOUR or (is_fx_only and (now.hour > 22 or (now.hour == 22 and now.minute >= 30))):
        logger.info(f"Auto-cron: Outside active market window ({now.strftime('%a %H:%M Tehran')}).")
        try:
            return refresh_dashboard_from_cache()
        except Exception:
            return False

    # 3. Morning wakeup check (10:00 - 10:25 Tehran, Mon-Fri)
    send_wakeup = False
    if now.hour == START_HOUR and now.minute <= 25 and should_send_wakeup(state, now=now):
        send_wakeup = True

    if ENABLE_EURUSD_SIGNALS:
        run_eurusd_scan(bot, is_manual=False, send_wakeup_msg=send_wakeup, state=state, now=now)
    if ENABLE_GOLD_SIGNALS:
        gold_state = state if not is_fx_only else load_state()
        run_gold_scan(bot, is_manual=False, send_wakeup_msg=(send_wakeup and not ENABLE_EURUSD_SIGNALS), state=gold_state, now=now)
    return True


def main():
    parser = argparse.ArgumentParser(description="Gold Multi-Engine Market Scanner")
    parser.add_argument("--auto",   action="store_true", help="Smart Tehran-clock mode for external cron")
    parser.add_argument("--manual", action="store_true", help="Manual scan (always reports status)")
    parser.add_argument("--wakeup", action="store_true", help="Send 10:00 AM wakeup message and scan")
    parser.add_argument("--sleep",  action="store_true", help="Send end-of-day goodnight message")
    parser.add_argument("--weekly-report", action="store_true", help="Send weekly TP/SL & lot-size PnL report")
    args = parser.parse_args()

    try:
        token, chat_ids = validate_telegram_config()
    except RuntimeError as e:
        logger.critical(str(e))
        sys.exit(1)

    token_filter = TokenRedactingFilter(token)
    for h in logging.getLogger().handlers:
        h.addFilter(token_filter)

    bot = TelegramBot(token, chat_ids)

    if args.weekly_report:
        logger.info("Generating and sending weekly performance report...")
        try:
            is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
            state = load_state(EURUSD_STATE_FILE) if is_fx else load_state()
            sent = send_weekly_report_if_needed(bot, state, force=True)
            _set_github_output("should_deploy", "true" if sent else "false")
        except Exception as e:
            logger.error(f"Error sending weekly report: {redact_secrets(e, token)}", exc_info=True)
            sys.exit(1)
        return

    if args.sleep:
        logger.info("Sending goodnight message...")
        try:
            is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
            state = load_state(EURUSD_STATE_FILE) if is_fx else load_state()
            _, should_deploy = send_sleep_if_needed(bot, state)
            _set_github_output("should_deploy", "true" if should_deploy else "false")
        except Exception as e:
            logger.error(f"Error sending goodnight message: {redact_secrets(e, token)}", exc_info=True)
            sys.exit(1)
        return

    if args.auto:
        logger.info("Running in smart --auto mode...")
        try:
            should_deploy = _run_auto_mode(bot)
            _set_github_output("should_deploy", "true" if should_deploy else "false")
        except Exception as e:
            logger.error(f"Error during auto scan: {redact_secrets(e, token)}", exc_info=True)
            sys.exit(1)
        return

    logger.info("Starting multi-timeframe scan (4H/1H/30M/15M/5M)...")
    try:
        is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
        state = load_state(EURUSD_STATE_FILE) if is_fx else load_state()
        send_wakeup = False
        if args.wakeup:
            if should_send_wakeup(state):
                send_wakeup = True
            else:
                logger.info("Wakeup message already sent today; running scan without duplicate wakeup.")
        if ENABLE_EURUSD_SIGNALS:
            run_eurusd_scan(bot, is_manual=args.manual, send_wakeup_msg=send_wakeup, state=state)
        if ENABLE_GOLD_SIGNALS:
            gold_state = state if not is_fx else load_state()
            run_gold_scan(
                bot,
                is_manual=args.manual,
                send_wakeup_msg=(send_wakeup and not ENABLE_EURUSD_SIGNALS),
                state=gold_state,
            )
        _set_github_output("should_deploy", "true")
    except Exception as e:
        safe_err = redact_secrets(e, token)
        logger.error(f"Error during scan: {safe_err}", exc_info=True)
        if args.manual or args.wakeup:
            bot.send_message(f"⚠️ خطا در اسکن بازار:\n`{safe_err[:200]}`")
        sys.exit(1)


if __name__ == "__main__":
    main()
