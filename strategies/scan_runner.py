"""
Shared scan pipeline used by both scan_once.py (GitHub Actions) and main.py (daemon).
"""
from datetime import datetime, timezone
import logging
import threading
from typing import Optional

from config import (
    ENABLE_EURUSD_SIGNALS,
    ENABLE_GBPUSD_SIGNALS,
    ENABLE_GOLD_SIGNALS,
    EURUSD_DAILY_MAX_LOSS_R,
    EURUSD_DECIMALS,
    EURUSD_MAX_SPREAD_PIPS,
    EURUSD_NEWS_AFTER_MIN,
    EURUSD_NEWS_BEFORE_MIN,
    EURUSD_PIP,
    EURUSD_STATE_FILE,
    GBPUSD_COMMISSION_PIPS,
    GBPUSD_DAILY_MAX_LOSS_R,
    GBPUSD_DECIMALS,
    GBPUSD_MAX_SAME_DIR_OPEN,
    GBPUSD_MAX_SPREAD_PIPS,
    GBPUSD_NEWS_AFTER_MIN,
    GBPUSD_NEWS_BEFORE_MIN,
    GBPUSD_PIP,
    GBPUSD_STATE_FILE,
    GBPUSD_STRATEGY_NAME,
    TIMEZONE,
)
from data.eurusd import (
    get_eurusd_15m,
    get_eurusd_1h,
    get_eurusd_30m,
    get_eurusd_5m,
    get_eurusd_price,
)
from data.gbpusd import (
    get_gbpusd_1h,
    get_gbpusd_15m,
    get_gbpusd_5m,
    get_gbpusd_price,
)
from data.gold import (
    get_gold_4h, get_gold_1h, get_gold_30m, get_gold_15m, get_gold_5m, get_gold_price,
)
from strategies.backtester import resample_ohlcv
from strategies.eurusd_engine import (
    assess_eurusd_portfolio_guard,
    can_send_eurusd_signal,
    get_eurusd_htf_bias,
    record_eurusd_signal,
    scan_eurusd_engines,
)
from strategies.gbpusd_engine import (
    can_send_gbpusd_signal,
    get_gbpusd_trend_label,
    record_gbpusd_signal,
    scan_gbpusd_engines,
)
from strategies.indicators import calculate_indicators
from strategies.multi_engine import (
    scan_all_engines, load_state, save_state, can_send_signal, record_signal, get_htf_bias,
)
from strategies.risk_guard import assess_market_risk
from bot.telegram_bot import TelegramBot
from bot.formatter import (
    format_signal, format_manual_status, format_lifecycle_event,
)
from data.dashboard_export import (
    _evaluate_open_signals,
    _load_history,
    export_dashboard_snapshot,
    get_economic_calendar,
)

logger = logging.getLogger("scanner")
_STATE_LOCK = threading.Lock()


def run_gold_scan(
    bot: TelegramBot,
    is_manual: bool = False,
    send_wakeup_msg: bool = False,
    target_chat_id: Optional[str] = None,
    state: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> None:
    """Fetch 4H/1H/30M/15M/5M Spot XAU/USD data, evaluate all engines, and alert Telegram."""
    df4h  = calculate_indicators(get_gold_4h())
    df1h  = calculate_indicators(get_gold_1h())
    df30m = calculate_indicators(get_gold_30m())
    df15m = calculate_indicators(get_gold_15m())
    df5m  = calculate_indicators(get_gold_5m())
    price = get_gold_price()

    htf_dir, htf_text = get_htf_bias(df4h, df1h)
    htf_bias = {"BUY": "BULLISH", "SELL": "BEARISH"}.get(htf_dir, "NEUTRAL")

    try:
        news_items = get_economic_calendar()
    except Exception:
        news_items = []
    risk_info = assess_market_risk(price, news_items)

    if ENABLE_GOLD_SIGNALS:
        candidates, htf_text, reason_1h = scan_all_engines(
            df4h, df1h, df30m, df15m, df5m, live_price=price["price"],
        )
    else:
        candidates = []
        reason_1h = "سیگنال‌دهی طلا موقتاً غیرفعال است"
        logger.info("Gold signals disabled (ENABLE_GOLD_SIGNALS=False); skipping signal engines.")

    with _STATE_LOCK:
        if state is None:
            state = load_state()

        sent_any = False
        emitted_signals = []

        for sig in candidates:
            same_bar_dup = bool(
                sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts
            )
            if is_manual:
                allowed = not same_bar_dup
                skip_msg = f"تکراری برای کندل {sig.candle_ts}" if same_bar_dup else ""
            else:
                allowed, skip_msg = can_send_signal(sig, state)

            if not allowed:
                if is_manual:
                    preview_msg = "📋 پیش‌نمایش اسکن دستی (قبلاً ثبت شده)\n━━━━━━━━━━━━━━\n" + format_signal(sig, price, risk_info=risk_info)
                    bot.send_message(preview_msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
                    sent_any = True
                    break
                logger.info(f"Skipped {sig.strategy_name} ({sig.direction}): {skip_msg}")
                continue

            next_num = int(state.get("last_signal_num", 0)) + 1
            sig.signal_num = next_num

            logger.info(
                f"Signal triggered: #{next_num} [{sig.strategy_name}] {sig.direction} "
                f"entry={sig.entry} TP={sig.take_profit} SL={sig.stop_loss} RR={sig.rr_ratio}"
            )
            msg = format_signal(sig, price, risk_info=risk_info)
            if bot.send_message(msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id):
                state["last_signal_num"] = next_num
                record_signal(sig, state)
                emitted_signals.append(sig)
                sent_any = True
                if is_manual:
                    break

        save_state(state)

        lifecycle_events = []
        try:
            lifecycle_events = export_dashboard_snapshot(
                price=price,
                df4h=df4h,
                df1h=df1h,
                df30m=df30m,
                df15m=df15m,
                df5m=df5m,
                htf_bias=htf_bias,
                htf_text=htf_text,
                reason_1h=reason_1h,
                emitted_signals=emitted_signals,
                risk_info=risk_info,
                news_items=news_items,
            ) or []
        except Exception as e:
            logger.warning(f"Dashboard export warning (non-fatal): {e}")

    for ev in lifecycle_events:
        try:
            bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
        except Exception as e:
            logger.warning(f"Lifecycle alert warning: {e}")

    if not sent_any and is_manual:
        status_msg = format_manual_status(price, df1h.iloc[-1], reason_1h, htf_bias=htf_text)
        bot.send_message(status_msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
        logger.info("Manual scan status sent to Telegram.")
    elif not sent_any:
        logger.info(f"Scan finished silently | {htf_text} | {reason_1h}")


def run_eurusd_scan(
    bot: TelegramBot,
    is_manual: bool = False,
    send_wakeup_msg: bool = False,
    target_chat_id: Optional[str] = None,
    state: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> None:
    """Fetch 1H/30M/15M/5M Spot EUR/USD data, enforce blocking risk & daily-loss guards, scan engines, and alert Telegram."""
    raw_1h = get_eurusd_1h()
    df1h   = calculate_indicators(raw_1h)
    try:
        df4h = calculate_indicators(resample_ohlcv(raw_1h, "4h"))
    except Exception:
        df4h = None
    df30m  = calculate_indicators(get_eurusd_30m())
    df15m  = calculate_indicators(get_eurusd_15m())
    df5m   = calculate_indicators(get_eurusd_5m())
    price  = get_eurusd_price()

    htf_dir, htf_text = get_eurusd_htf_bias(df1h)
    htf_bias = {"BUY": "BULLISH", "SELL": "BEARISH"}.get(htf_dir, "NEUTRAL")

    now_utc = (
        now.astimezone(timezone.utc)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=timezone.utc) if now is not None else None)
    )

    try:
        news_items = get_economic_calendar()
    except Exception:
        news_items = []
    risk_info = assess_market_risk(
        price,
        news_items,
        now_utc=now_utc,
        news_window_before_min=EURUSD_NEWS_BEFORE_MIN,
        news_window_after_min=EURUSD_NEWS_AFTER_MIN,
        max_spread_alert=EURUSD_MAX_SPREAD_PIPS,
        pip_size=EURUSD_PIP,
        spread_digits=1,
        currencies=("USD", "EUR"),
        block_on_warning=True,
    )

    if not ENABLE_EURUSD_SIGNALS:
        candidates = []
        reason = "سیگنال‌دهی EUR/USD موقتاً غیرفعال است"
        logger.info("EUR/USD signals disabled (ENABLE_EURUSD_SIGNALS=False).")
    elif risk_info.get("blocked"):
        candidates = []
        reason = f"ورود مسدود شد: {risk_info['block_reason']}"
        logger.info(f"EUR/USD scan blocked by risk guard: {risk_info['block_reason']}")
    else:
        # Stage-2 EUR engine cross-confirms direction with loose GBP/USD H1 trend.
        try:
            gbp_df1h = calculate_indicators(get_gbpusd_1h())
        except Exception as gbp_exc:
            logger.warning(f"EUR/USD XCF: GBP 1H fetch failed, pullback engine will stay silent: {gbp_exc}")
            gbp_df1h = None
        candidates, htf_text, reason = scan_eurusd_engines(
            df1h,
            df30m,
            df15m,
            df5m,
            live_price=price["price"],
            now_utc=now_utc,
            bid_price=price.get("bid"),
            ask_price=price.get("ask"),
            gbp_df1h=gbp_df1h,
        )

    with _STATE_LOCK:
        if state is None:
            state = load_state(EURUSD_STATE_FILE)

        blocked_dirs = set()
        try:
            hist_signals = [dict(s) for s in (_load_history().get("signals") or [])]
            if hist_signals and df5m is not None and not df5m.empty:
                _evaluate_open_signals(hist_signals, df5m, active_symbol="EUR/USD")
            guard = assess_eurusd_portfolio_guard(hist_signals, now_utc=now_utc)
            blocked_dirs = set(guard.get("blocked_directions") or set())
            if not is_manual and guard.get("daily_loss_blocked"):
                candidates = []
                reason = (
                    f"سقف ضرر روزانه ({guard['daily_net_r']:+.2f}R <= -{EURUSD_DAILY_MAX_LOSS_R:.1f}R) "
                    "فعال شد — ورود جدید تا سشن بعد متوقف است"
                )
                logger.info(f"EUR/USD daily loss guard active: {guard['daily_net_r']}R")
        except Exception as e:
            logger.warning(f"EUR/USD portfolio guard check warning (non-fatal): {e}")

        sent_any = False
        emitted_signals = []

        for sig in candidates:
            session_key = getattr(sig, "session_key", "")
            same_bar_dup = bool(
                (sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts)
                or (session_key and session_key in state.get("fired_sessions", []))
            )
            if is_manual:
                allowed = not same_bar_dup
                skip_msg = "قبلاً در این کندل/سشن ثبت شده است" if same_bar_dup else ""
            else:
                if sig.direction in blocked_dirs:
                    allowed = False
                    skip_msg = f"معامله باز هم‌جهت ({sig.direction}) در حال حاضر فعال است"
                else:
                    allowed, skip_msg = can_send_eurusd_signal(sig, state, now_utc=now_utc)

            if not allowed:
                if is_manual:
                    preview_msg = "📋 پیش‌نمایش اسکن دستی (قبلاً ثبت شده)\n━━━━━━━━━━━━━━\n" + format_signal(sig, price, risk_info=risk_info)
                    bot.send_message(preview_msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
                    sent_any = True
                    break
                logger.info(f"Skipped EUR/USD {sig.strategy_name} ({sig.direction}): {skip_msg}")
                continue

            next_num = int(state.get("last_signal_num", 0)) + 1
            sig.signal_num = next_num

            logger.info(
                f"EUR/USD Signal triggered: #{next_num} [{sig.strategy_name}] {sig.direction} "
                f"entry={sig.entry:.5f} TP={sig.take_profit:.5f} SL={sig.stop_loss:.5f} RR={sig.rr_ratio}"
            )
            msg = format_signal(sig, price, risk_info=risk_info)
            if bot.send_message(msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id):
                state["last_signal_num"] = next_num
                record_eurusd_signal(sig, state, now_utc=now_utc)
                emitted_signals.append(sig)
                blocked_dirs.add(sig.direction)
                sent_any = True
                break  # one FX signal per symbol per scan (no opposite-direction pairs)

        save_state(state, EURUSD_STATE_FILE)

        lifecycle_events = []
        try:
            lifecycle_events = export_dashboard_snapshot(
                price=price,
                df4h=df4h,
                df1h=df1h,
                df30m=df30m,
                df15m=df15m,
                df5m=df5m,
                htf_bias=htf_bias,
                htf_text=htf_text,
                reason_1h=reason,
                emitted_signals=emitted_signals,
                risk_info=risk_info,
                news_items=news_items,
                symbol="EUR/USD",
                price_decimals=EURUSD_DECIMALS,
            ) or []
        except Exception as e:
            logger.warning(f"EUR/USD dashboard export warning (non-fatal): {e}")

    for ev in lifecycle_events:
        try:
            bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
        except Exception as e:
            logger.warning(f"EUR/USD lifecycle alert warning: {e}")

    if not sent_any and is_manual:
        status_msg = format_manual_status(
            price,
            df1h.iloc[-1],
            reason,
            htf_bias=htf_text,
            symbol="EUR/USD",
            decimals=EURUSD_DECIMALS,
            engine_note="در حال رصد موتور EUR/USD (پولبک روند 30M + تأیید پوند | 07-16 UTC) | تنظیم ترندو ECN",
        )
        bot.send_message(status_msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
        logger.info("Manual EUR/USD scan status sent to Telegram.")
    elif not sent_any:
        logger.info(f"EUR/USD scan finished silently | {htf_text} | {reason}")


def run_gbpusd_scan(
    bot: TelegramBot,
    is_manual: bool = False,
    target_chat_id: Optional[str] = None,
    state: Optional[dict] = None,
    now: Optional[datetime] = None,
    notify_manual_status: bool = False,
) -> None:
    """Fetch isolated GBP/USD 1H/5M data, run 'استراتژی زن خیانتکار', and persist in isolated gbpusd store."""
    raw_1h = get_gbpusd_1h()
    try:
        df1h = calculate_indicators(raw_1h)
    except Exception:
        df1h = raw_1h
    try:
        df15m = calculate_indicators(get_gbpusd_15m())
    except Exception:
        df15m = get_gbpusd_15m()
    df5m = get_gbpusd_5m()
    price = get_gbpusd_price()

    htf_dir, htf_text = get_gbpusd_trend_label(df1h)
    htf_bias = {"BUY": "BULLISH", "SELL": "BEARISH"}.get(htf_dir, "NEUTRAL")

    now_utc = (
        now.astimezone(timezone.utc)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=timezone.utc) if now is not None else None)
    )

    try:
        news_items = get_economic_calendar()
    except Exception:
        news_items = []
    risk_info = assess_market_risk(
        price,
        news_items,
        now_utc=now_utc,
        news_window_before_min=GBPUSD_NEWS_BEFORE_MIN,
        news_window_after_min=GBPUSD_NEWS_AFTER_MIN,
        max_spread_alert=GBPUSD_MAX_SPREAD_PIPS,
        pip_size=GBPUSD_PIP,
        spread_digits=1,
        currencies=("USD", "GBP"),
        block_on_warning=True,
    )

    if not ENABLE_GBPUSD_SIGNALS:
        candidates = []
        reason = f"سیگنال‌دهی {GBPUSD_STRATEGY_NAME} غیرفعال است"
        logger.info("GBP/USD signals disabled (ENABLE_GBPUSD_SIGNALS=False).")
    elif risk_info.get("blocked"):
        candidates = []
        reason = f"ورود مسدود شد: {risk_info['block_reason']}"
        logger.info(f"GBP/USD scan blocked by risk guard: {risk_info['block_reason']}")
    else:
        candidates, htf_text, reason = scan_gbpusd_engines(
            df15m,
            df1h,
            live_price=price["price"],
            now_utc=now_utc,
            bid_price=price.get("bid"),
            ask_price=price.get("ask"),
        )

    with _STATE_LOCK:
        if state is None:
            state = load_state(GBPUSD_STATE_FILE)

        blocked_dirs = set()
        try:
            hist_signals = [dict(s) for s in (_load_history().get("gbpusd_signals") or [])]
            if hist_signals and df5m is not None and not df5m.empty:
                _evaluate_open_signals(hist_signals, df5m, active_symbol="GBP/USD")
            guard = assess_eurusd_portfolio_guard(
                hist_signals,
                now_utc=now_utc,
                max_same_dir_open=GBPUSD_MAX_SAME_DIR_OPEN,
                max_daily_loss_r=GBPUSD_DAILY_MAX_LOSS_R,
                symbol="GBP/USD",
                commission_pips=GBPUSD_COMMISSION_PIPS,
                pip_size=GBPUSD_PIP,
            )
            blocked_dirs = set(guard.get("blocked_directions") or set())
            if not is_manual and guard.get("daily_loss_blocked"):
                candidates = []
                reason = (
                    f"سقف ضرر روزانه ({guard['daily_net_r']:+.2f}R <= -{GBPUSD_DAILY_MAX_LOSS_R:.1f}R) "
                    "فعال شد — ورود جدید متوقف است"
                )
                logger.info(f"GBP/USD daily loss guard active: {guard['daily_net_r']}R")
        except Exception as e:
            logger.warning(f"GBP/USD portfolio guard check warning (non-fatal): {e}")

        sent_any = False
        emitted_signals = []

        for sig in candidates:
            same_bar_dup = bool(
                sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts
            )
            if is_manual:
                allowed = not same_bar_dup
                skip_msg = "قبلاً در این کندل 1H ثبت شده است" if same_bar_dup else ""
            else:
                if sig.direction in blocked_dirs:
                    allowed = False
                    skip_msg = f"معامله باز هم‌جهت ({sig.direction}) در حال حاضر فعال است"
                else:
                    allowed, skip_msg = can_send_gbpusd_signal(sig, state, now_utc=now_utc)

            if not allowed:
                if is_manual:
                    preview_msg = "📋 پیش‌نمایش اسکن دستی (قبلاً ثبت شده)\n━━━━━━━━━━━━━━\n" + format_signal(sig, price, risk_info=risk_info)
                    bot.send_message(preview_msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
                    sent_any = True
                    break
                logger.info(f"Skipped GBP/USD {sig.strategy_name} ({sig.direction}): {skip_msg}")
                continue

            next_num = int(state.get("last_signal_num", 0)) + 1
            sig.signal_num = next_num

            logger.info(
                f"GBP/USD Signal triggered: #{next_num} [{sig.strategy_name}] {sig.direction} "
                f"entry={sig.entry:.5f} TP={sig.take_profit:.5f} SL={sig.stop_loss:.5f} RR={sig.rr_ratio}"
            )
            msg = format_signal(sig, price, risk_info=risk_info)
            if bot.send_message(msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id):
                state["last_signal_num"] = next_num
                record_gbpusd_signal(sig, state, now_utc=now_utc)
                emitted_signals.append(sig)
                blocked_dirs.add(sig.direction)
                sent_any = True
                break  # one FX signal per symbol per scan (no opposite-direction pairs)

        save_state(state, GBPUSD_STATE_FILE)

        lifecycle_events = []
        try:
            lifecycle_events = export_dashboard_snapshot(
                price=price,
                df4h=None,
                df1h=df1h,
                df30m=None,
                df15m=df15m,
                df5m=df5m,
                htf_bias=htf_bias,
                htf_text=htf_text,
                reason_1h=reason,
                emitted_signals=emitted_signals,
                risk_info=risk_info,
                news_items=news_items,
                symbol="GBP/USD",
                price_decimals=GBPUSD_DECIMALS,
                preserve_primary_market=True,
            ) or []
        except Exception as e:
            logger.warning(f"GBP/USD dashboard export warning (non-fatal): {e}")

    for ev in lifecycle_events:
        try:
            bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
        except Exception as e:
            logger.warning(f"GBP/USD lifecycle alert warning: {e}")

    if not sent_any and is_manual and notify_manual_status:
        status_msg = format_manual_status(
            price,
            df1h.iloc[-1],
            reason,
            htf_bias=htf_text,
            symbol="GBP/USD",
            decimals=GBPUSD_DECIMALS,
            engine_note="بخش مجزا: پولبک روزانه پوند (15M Day Pullback 07-17 UTC | RR 1.5)",
        )
        bot.send_message(status_msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
        logger.info("Manual GBP/USD scan status sent to Telegram.")
    elif not sent_any:
        logger.info(f"GBP/USD ({GBPUSD_STRATEGY_NAME}) scan finished silently | {htf_text} | {reason}")
