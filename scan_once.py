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
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    ENABLE_AI_SIGNALS,
    ENABLE_EURUSD_SIGNALS,
    ENABLE_GBPUSD_SIGNALS,
    ENABLE_GOLD_MOM15_SIGNALS,
    ENABLE_GOLD_PB_SIGNALS,
    ENABLE_GOLD_SIGNALS,
    ENABLE_GOLD_SR_FLIP_SIGNALS,
    EURUSD_DECIMALS,
    EURUSD_STATE_FILE,
    GBPUSD_STRATEGY_NAME,
    GEMINI_API_KEY,
    GOLD_PB_STRATEGY_NAME,
    START_HOUR,
    TIMEZONE,
    validate_telegram_config,
)
from data.btc import get_btc_candles
from data.eurusd import get_eurusd_5m, get_eurusd_price
from data.gbpusd import get_gbpusd_5m
from data.gold import get_gold_5m, get_gold_price
from data.dashboard_export import _load_history, refresh_dashboard_from_cache
from strategies.multi_engine import load_state, save_state
from strategies.scan_runner import (
    consume_trade_event_flag,
    reset_trade_event_flag,
    run_ai_scan,
    run_btc_sweep_scan,
    run_eurusd_scan,
    run_gbpusd_scan,
    run_gold_pb_scan,
    run_gold_scan,
)
from strategies.weekly_report import (
    generate_live_ai_stats,
    generate_live_daily_stats,
    generate_live_weekly_stats,
    get_session_window_utc,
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
    """Wakeup notifications are disabled."""
    return False


def _build_extra_report_sections(
    eur_df5m,
    is_fx: bool,
    now: Optional[datetime],
    now_utc: datetime,
    weekly: bool = False,
) -> list[tuple[str, dict]]:
    """Build GBP/USD, BTCUSD, and Gemini AI sections for daily/weekly Telegram reports."""
    extra_sections: list[tuple[str, dict]] = []
    gbp_df5m = None
    if ENABLE_GBPUSD_SIGNALS:
        try:
            gbp_df5m = get_gbpusd_5m(limit=1500)
        except Exception as e:
            logger.warning(f"Could not fetch GBP/USD 5m bars for report refresh: {e}")
        try:
            gbp_stats = (
                generate_live_weekly_stats(symbol="GBP/USD", df5m=gbp_df5m, now_utc=now_utc)
                if weekly
                else generate_live_daily_stats(symbol="GBP/USD", df5m=gbp_df5m, now=now)
            )
            extra_sections.append((f"{GBPUSD_STRATEGY_NAME} (GBP/USD)", gbp_stats))
        except Exception as e:
            logger.warning(f"GBP/USD report stats error: {e}")

    if not is_fx:
        return extra_sections

    try:
        hist = _load_history()
    except Exception:
        hist = {}

    btc_sigs = hist.get("btcusd_signals", []) or []
    ai_sigs = hist.get("ai_signals", []) or []
    has_open_btc = any(r.get("auto_outcome", "OPEN") == "OPEN" for r in btc_sigs)
    has_open_ai_btc = any(
        r.get("auto_outcome", "OPEN") == "OPEN" and r.get("symbol") in ("BTC/USD", "BTCUSD")
        for r in ai_sigs
    )
    btc_df5m = None
    if has_open_btc or has_open_ai_btc:
        try:
            btc_df5m = get_btc_candles("5m", 1500)
        except Exception as e:
            logger.warning(f"Could not fetch BTC 5m bars for report refresh: {e}")

    try:
        btc_stats = (
            generate_live_weekly_stats(symbol="BTCUSD", df5m=btc_df5m, now_utc=now_utc)
            if weekly
            else generate_live_daily_stats(symbol="BTCUSD", df5m=btc_df5m, now=now)
        )
        extra_sections.append(("سویپ نقدینگی BTC (BTCUSD)", btc_stats))
    except Exception as e:
        logger.warning(f"BTCUSD report stats error: {e}")

    xau_sigs = hist.get("xauusd_signals", []) or []
    if ENABLE_GOLD_PB_SIGNALS or ENABLE_GOLD_SR_FLIP_SIGNALS or ENABLE_GOLD_MOM15_SIGNALS or xau_sigs:
        xau_df5m = None
        if any(r.get("auto_outcome", "OPEN") == "OPEN" for r in xau_sigs):
            try:
                xau_df5m = get_gold_5m(limit=1500)
            except Exception as e:
                logger.warning(f"Could not fetch Gold 5m bars for report refresh: {e}")
        try:
            xau_stats = (
                generate_live_weekly_stats(symbol="XAU/USD", df5m=xau_df5m, now_utc=now_utc)
                if weekly
                else generate_live_daily_stats(symbol="XAU/USD", df5m=xau_df5m, now=now)
            )
            extra_sections.append((f"{GOLD_PB_STRATEGY_NAME} (XAU/USD)", xau_stats))
        except Exception as e:
            logger.warning(f"XAU/USD report stats error: {e}")

    if (ENABLE_AI_SIGNALS and (GEMINI_API_KEY or (CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID))) or ai_sigs:
        try:
            eval_map = {"EUR/USD": eur_df5m, "GBP/USD": gbp_df5m, "BTC/USD": btc_df5m, "BTCUSD": btc_df5m}
            ai_stats = generate_live_ai_stats(
                eval_5m_map=eval_map,
                now=now,
                now_utc=now_utc,
                weekly=weekly,
            )
            extra_sections.append(("تحلیل تستی گوگل (AI Price Action)", ai_stats))
        except Exception as e:
            logger.warning(f"AI report stats error: {e}")

    return extra_sections


def send_sleep_if_needed(
    bot: TelegramBot,
    state: dict,
    now: Optional[datetime] = None,
    state_path: Optional[str] = None,
) -> tuple[bool, bool]:
    """
    Send end-of-day report at most once per Tehran trading session (10:00 -> 00:00+1)
    using state file. Returns (sent_sleep_msg, should_deploy_dashboard).
    """
    now = now or datetime.now(TIMEZONE)
    now_utc = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    _, _, session_key, session_label = get_session_window_utc(now)
    is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
    sym = "EUR/USD" if is_fx else "XAU/USD"
    resolved_state_path = state_path or (EURUSD_STATE_FILE if is_fx else None)

    if state.get("last_sleep_session") == session_key:
        logger.info("Goodnight message already sent for this trading session; skipping.")
        changed = False
        try:
            changed = refresh_dashboard_from_cache()
        except Exception:
            pass
        return False, changed

    price = get_eurusd_price() if is_fx else get_gold_price()
    df5m = None
    try:
        df5m = get_eurusd_5m(limit=1500) if is_fx else get_gold_5m(limit=1500)
    except Exception as e:
        logger.warning(f"Could not fetch 5m bars for daily report refresh: {e}")

    daily_stats = generate_live_daily_stats(symbol=sym, df5m=df5m, now=now)
    extra_sections = _build_extra_report_sections(df5m, is_fx=is_fx, now=now, now_utc=now_utc, weekly=False)

    sleep_msg = format_sleep_message(
        price,
        symbol=sym,
        decimals=EURUSD_DECIMALS if is_fx else 2,
        stats=daily_stats,
        session_date_label=session_label,
        extra_sections=extra_sections or None,
    )
    sent = bot.send_message(sleep_msg, reply_markup=bot.get_main_keyboard())
    if sent:
        state["last_sleep_session"] = session_key
        state["last_sleep_date"] = session_key
        if resolved_state_path:
            save_state(state, resolved_state_path)
        else:
            save_state(state)
        logger.info(f"Goodnight message sent for session {session_key}.")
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
    extra_sections = _build_extra_report_sections(df5m, is_fx=is_fx, now=now, now_utc=now_utc, weekly=True)

    sent = bot.send_message(
        format_weekly_report(stats, extra_sections=extra_sections or None),
        reply_markup=bot.get_main_keyboard(),
    )
    if sent:
        mark_weekly_report_sent(state, now_utc=now_utc)
        if resolved_state_path:
            save_state(state, resolved_state_path)
        else:
            save_state(state)
        logger.info(f"Weekly report sent ({stats['week_key']}, total={stats['total']}).")
    return sent


_PAGES_DEPLOY_INTERVAL_MIN = 15


def _should_deploy_dashboard(
    state: dict,
    now: datetime,
    has_trade_event: bool = False,
    min_interval_min: int = _PAGES_DEPLOY_INTERVAL_MIN,
) -> bool:
    """Throttle routine GitHub Pages deploys (~4/hr max) while deploying immediately on trade events."""
    now_utc = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if has_trade_event:
        state["last_pages_deploy_utc"] = now_utc.isoformat()
        return True
    last_iso = state.get("last_pages_deploy_utc")
    if last_iso:
        try:
            last_dt = datetime.fromisoformat(str(last_iso))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            if (now_utc - last_dt).total_seconds() < (min_interval_min - 0.5) * 60.0:
                return False
        except Exception:
            pass
    state["last_pages_deploy_utc"] = now_utc.isoformat()
    return True


def _run_auto_mode(bot: TelegramBot, now: Optional[datetime] = None) -> bool:
    """Smart Tehran-time handler for external 5-min cron triggers. Returns should_deploy."""
    now = now or datetime.now(TIMEZONE)
    wd = now.weekday()  # Mon=0 .. Fri=4, Sat=5, Sun=6
    is_fx_only = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
    state = load_state(EURUSD_STATE_FILE) if is_fx_only else load_state()

    state_path = EURUSD_STATE_FILE if is_fx_only else None

    # 1. End-of-day sleep check (+ Friday end-of-week report at 00:00-00:40 Tehran = Sat midnight)
    if now.hour == 0 and now.minute <= 40 and wd in (1, 2, 3, 4, 5):
        _, should_deploy = send_sleep_if_needed(bot, state, now=now, state_path=state_path)
        if wd == 5:
            if send_weekly_report_if_needed(bot, state, now=now, state_path=state_path):
                should_deploy = True
        return should_deploy

    # 2. Skip weekends (Sat/Sun) and off-hours (before 10:00 AM Tehran)
    if wd in (5, 6) or now.hour < START_HOUR:
        logger.info(f"Auto-cron: Outside active market window ({now.strftime('%a %H:%M Tehran')}).")
        try:
            return refresh_dashboard_from_cache()
        except Exception:
            return False

    # 3. Scan active engines (wakeup message disabled)
    reset_trade_event_flag()
    if ENABLE_EURUSD_SIGNALS:
        run_eurusd_scan(bot, is_manual=False, send_wakeup_msg=False, state=state, now=now)
    if ENABLE_GBPUSD_SIGNALS:
        try:
            run_gbpusd_scan(bot, is_manual=False, now=now)
        except Exception as e:
            logger.warning(f"GBP/USD auto scan warning (non-fatal): {e}")
    try:
        run_ai_scan(bot, is_manual=False, now=now)
    except Exception as e:
        logger.warning(f"AI Price-Action auto scan warning (non-fatal): {e}")
    try:
        run_btc_sweep_scan(bot, is_manual=False, now=now)
    except Exception as e:
        logger.warning(f"BTC sweep auto scan warning (non-fatal): {e}")
    if ENABLE_GOLD_PB_SIGNALS or ENABLE_GOLD_SR_FLIP_SIGNALS or ENABLE_GOLD_MOM15_SIGNALS:
        try:
            run_gold_pb_scan(bot, is_manual=False, now=now)
        except Exception as e:
            logger.warning(f"Gold PB auto scan warning (non-fatal): {e}")
    if ENABLE_GOLD_SIGNALS:
        gold_state = state if not is_fx_only else load_state()
        run_gold_scan(bot, is_manual=False, send_wakeup_msg=False, state=gold_state, now=now)

    has_trade_event = consume_trade_event_flag()
    should_deploy = _should_deploy_dashboard(state, now, has_trade_event=has_trade_event)
    if should_deploy:
        if state_path:
            save_state(state, state_path)
        else:
            save_state(state)
    return should_deploy


def main():
    parser = argparse.ArgumentParser(description="Gold Multi-Engine Market Scanner")
    parser.add_argument("--auto",   action="store_true", help="Smart Tehran-clock mode for external cron")
    parser.add_argument("--manual", action="store_true", help="Manual scan (always reports status)")
    parser.add_argument("--wakeup", action="store_true", help="Send 10:00 AM wakeup message and scan")
    parser.add_argument("--sleep",  action="store_true", help="Send end-of-day goodnight message")
    parser.add_argument("--weekly-report", action="store_true", help="Send weekly TP/SL & lot-size PnL report")
    parser.add_argument("--force", action="store_true", help="Force weekly report even if already sent this week")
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
            state_path = EURUSD_STATE_FILE if is_fx else None
            state = load_state(state_path) if state_path else load_state()
            sent = send_weekly_report_if_needed(bot, state, force=args.force, state_path=state_path)
            _set_github_output("should_deploy", "true" if sent else "false")
        except Exception as e:
            logger.error(f"Error sending weekly report: {redact_secrets(e, token)}", exc_info=True)
            sys.exit(1)
        return

    if args.sleep:
        logger.info("Sending goodnight message...")
        try:
            is_fx = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
            state_path = EURUSD_STATE_FILE if is_fx else None
            state = load_state(state_path) if state_path else load_state()
            _, should_deploy = send_sleep_if_needed(bot, state, state_path=state_path)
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
        if ENABLE_EURUSD_SIGNALS:
            run_eurusd_scan(bot, is_manual=args.manual, send_wakeup_msg=False, state=state)
        if ENABLE_GBPUSD_SIGNALS:
            try:
                run_gbpusd_scan(bot, is_manual=args.manual, notify_manual_status=False)
            except Exception as e:
                logger.warning(f"GBP/USD scan warning (non-fatal): {e}")
        try:
            run_ai_scan(bot, is_manual=args.manual)
        except Exception as e:
            logger.warning(f"AI Price-Action scan warning (non-fatal): {e}")
        try:
            run_btc_sweep_scan(bot, is_manual=args.manual)
        except Exception as e:
            logger.warning(f"BTC sweep scan warning (non-fatal): {e}")
        if ENABLE_GOLD_PB_SIGNALS or ENABLE_GOLD_SR_FLIP_SIGNALS or ENABLE_GOLD_MOM15_SIGNALS:
            try:
                run_gold_pb_scan(bot, is_manual=args.manual)
            except Exception as e:
                logger.warning(f"Gold PB scan warning (non-fatal): {e}")
        if ENABLE_GOLD_SIGNALS:
            gold_state = state if not is_fx else load_state()
            run_gold_scan(
                bot,
                is_manual=args.manual,
                send_wakeup_msg=False,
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
