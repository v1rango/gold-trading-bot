"""
Shared scan pipeline used by both scan_once.py (GitHub Actions) and main.py (daemon).
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
import threading
from typing import Optional

from config import (
    AI_HISTORY_FILE,
    AI_MIN_CONFIDENCE,
    AI_MODEL,
    AI_PROVIDER,
    AI_STATE_FILE,
    AI_THINKING_LEVEL,
    BTC_DECIMALS,
    BTC_MAX_SPREAD_USD,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_AI_MODEL,
    CLOUDFLARE_API_TOKEN,
    CLOUDFLARE_REASONING_EFFORT,
    ENABLE_AI_SIGNALS,
    ENABLE_EURUSD_SIGNALS,
    ENABLE_GBPUSD_SIGNALS,
    ENABLE_GOLD_MOM15_SIGNALS,
    ENABLE_GOLD_PB_SIGNALS,
    ENABLE_GOLD_SIGNALS,
    ENABLE_GOLD_SR_FLIP_SIGNALS,
    GEMINI_API_KEY,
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
    GOLD_MOM15_STRATEGY_NAME,
    GOLD_PB_COMMISSION_USD,
    GOLD_PB_DAILY_MAX_LOSS_R,
    GOLD_PB_DECIMALS,
    GOLD_PB_HISTORY_FILE,
    GOLD_PB_MAX_SPREAD_USD,
    GOLD_PB_MAX_WAIT_MIN,
    GOLD_PB_NEWS_AFTER_MIN,
    GOLD_PB_NEWS_BEFORE_MIN,
    GOLD_PB_STATE_FILE,
    GOLD_PB_STRATEGY_NAME,
    GOLD_SR_FLIP_STRATEGY_NAME,
    TIMEZONE,
)
from data.eurusd import (
    get_eurusd_15m,
    get_eurusd_1h,
    get_eurusd_30m,
    get_eurusd_5m,
    get_eurusd_price,
)
from data.btc import get_btc_candles, get_btc_price
from data.gbpusd import (
    get_gbpusd_1h,
    get_gbpusd_15m,
    get_gbpusd_30m,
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
    format_ai_signal, format_signal, format_manual_status, format_lifecycle_event,
)
from strategies.ai_price_action import (
    AI_STRATEGY_NAME,
    build_snapshot,
    call_cloudflare_batch,
    call_gemini_batch,
    should_analyze,
    validate_decisions,
    validate_decisions_with_reasons,
)
from strategies.btc_sweep_engine import BTC_SWEEP_STRATEGY_NAME, scan_btc_sweep_engine
from strategies.gold_pb_engine import (
    can_send_gold_pb_signal,
    record_gold_pb_signal,
    scan_gold_pb_engine,
)
from strategies.gold_sr_flip_engine import (
    can_send_gold_v2_signal,
    record_gold_v2_signal,
    scan_gold_mom_15m,
    scan_gold_sr_flip_1h,
)
from data.dashboard_export import (
    _evaluate_open_signals,
    _load_history,
    export_btcusd_dashboard_snapshot,
    export_dashboard_snapshot,
    export_xauusd_dashboard_snapshot,
    get_economic_calendar,
)
from data.mongo_store import (
    is_mongo_enabled,
    mongo_load_collection,
    mongo_save_collection,
    mongo_update_market_snapshot,
)

logger = logging.getLogger("scanner")
_STATE_LOCK = threading.Lock()
_TRADE_EVENT_THIS_RUN = False


def reset_trade_event_flag() -> None:
    global _TRADE_EVENT_THIS_RUN
    _TRADE_EVENT_THIS_RUN = False


def mark_trade_event_flag() -> None:
    global _TRADE_EVENT_THIS_RUN
    _TRADE_EVENT_THIS_RUN = True


def consume_trade_event_flag() -> bool:
    global _TRADE_EVENT_THIS_RUN
    val = _TRADE_EVENT_THIS_RUN
    _TRADE_EVENT_THIS_RUN = False
    return val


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

    if emitted_signals or lifecycle_events:
        mark_trade_event_flag()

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

    if emitted_signals or lifecycle_events:
        mark_trade_event_flag()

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

    if emitted_signals or lifecycle_events:
        mark_trade_event_flag()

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


# ── AI Price-Action test engine (Gemini batch, bar-close triggered) ──────────

_AI_WINDOWS_UTC = {"EURUSD": (7, 16), "GBPUSD": (7, 17), "BTCUSD": (7, 21)}
_AI_LABELS = {"EURUSD": "EUR/USD", "GBPUSD": "GBP/USD", "BTCUSD": "BTC/USD"}


def _load_ai_history() -> list:
    return _load_collection_with_mongo(AI_HISTORY_FILE, "ai_signals")


def _save_ai_history(records: list) -> None:
    _save_collection_with_mongo(AI_HISTORY_FILE, "ai_signals", records)


def _sync_ai_status(
    state: dict,
    status: str,
    now_utc: datetime,
    detail: str = "",
    summary: Optional[dict] = None,
    model: Optional[str] = None,
) -> None:
    ts_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    active_model = model or (
        CLOUDFLARE_AI_MODEL
        if ((AI_PROVIDER == "cloudflare") or (not AI_PROVIDER and CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID))
        else AI_MODEL
    )
    state["last_status"] = status
    state["last_status_utc"] = ts_iso
    if detail:
        state["last_status_detail"] = detail[:240]
    if summary is not None:
        state["last_batch_summary"] = summary
    if is_mongo_enabled():
        try:
            mongo_update_market_snapshot(
                "ai_status",
                {
                    "status": status,
                    "updated_at_utc": ts_iso,
                    "model": active_model,
                    "detail": (detail or state.get("last_status_detail") or "")[:240],
                    "last_batch_summary": summary if summary is not None else state.get("last_batch_summary", {}),
                },
            )
        except Exception as e:
            logger.warning(f"AI status Mongo sync warning: {e}")


def run_ai_scan(
    bot: TelegramBot,
    is_manual: bool = False,
    target_chat_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> None:
    """Batch AI Price-Action analysis on each newly closed 30M bar (Cloudflare Workers AI / Gemini fallback)."""
    now_utc = (
        now.astimezone(timezone.utc)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=timezone.utc) if now is not None else datetime.now(timezone.utc))
    )
    has_cf = bool(CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID)
    has_gem = bool(GEMINI_API_KEY)
    prefer_cf = (AI_PROVIDER == "cloudflare") or (not AI_PROVIDER and has_cf)
    if AI_PROVIDER == "gemini" and has_gem:
        prefer_cf = False

    if not ENABLE_AI_SIGNALS or (not has_cf and not has_gem):
        reason_code = "disabled_flag_off" if not ENABLE_AI_SIGNALS else "disabled_no_key"
        logger.info(f"AI engine disabled ({reason_code}); skipping.")
        try:
            with _STATE_LOCK:
                st = load_state(AI_STATE_FILE)
                _sync_ai_status(st, reason_code, now_utc, detail="AI credentials unset or ENABLE_AI_SIGNALS=false")
                save_state(st, AI_STATE_FILE)
        except Exception:
            pass
        return
    try:
        news_items = get_economic_calendar()
    except Exception:
        news_items = []

    def _upcoming(minutes: int = 60) -> list:
        out = []
        for ev in news_items or []:
            if str(ev.get("impact", "")).strip() != "High" or not ev.get("date_utc"):
                continue
            try:
                ev_dt = datetime.fromisoformat(str(ev["date_utc"]).replace("Z", "+00:00"))
                if ev_dt.tzinfo is None:
                    ev_dt = ev_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            delta = (ev_dt - now_utc).total_seconds() / 60.0
            if 0 <= delta <= minutes:
                out.append({"title": ev.get("title", ""), "country": ev.get("country", ""),
                            "in_minutes": round(delta)})
        return out

    # --- fetch per-symbol context (failures skip only that symbol) ---
    symbol_fetch = {}
    try:
        _p = get_eurusd_price()
        symbol_fetch["EURUSD"] = (
            calculate_indicators(get_eurusd_30m()), calculate_indicators(get_eurusd_1h()), _p,
            assess_market_risk(_p, news_items, now_utc=now_utc,
                               news_window_before_min=EURUSD_NEWS_BEFORE_MIN,
                               news_window_after_min=EURUSD_NEWS_AFTER_MIN,
                               max_spread_alert=EURUSD_MAX_SPREAD_PIPS, pip_size=EURUSD_PIP,
                               spread_digits=1, currencies=("USD", "EUR"), block_on_warning=True),
        )
    except Exception as e:
        logger.warning(f"AI EUR/USD fetch warning: {e}")
    try:
        _p = get_gbpusd_price()
        symbol_fetch["GBPUSD"] = (
            calculate_indicators(get_gbpusd_30m()), calculate_indicators(get_gbpusd_1h()), _p,
            assess_market_risk(_p, news_items, now_utc=now_utc,
                               news_window_before_min=GBPUSD_NEWS_BEFORE_MIN,
                               news_window_after_min=GBPUSD_NEWS_AFTER_MIN,
                               max_spread_alert=GBPUSD_MAX_SPREAD_PIPS, pip_size=GBPUSD_PIP,
                               spread_digits=1, currencies=("USD", "GBP"), block_on_warning=True),
        )
    except Exception as e:
        logger.warning(f"AI GBP/USD fetch warning: {e}")
    try:
        _p = get_btc_price()
        _bid, _ask = _p.get("bid"), _p.get("ask")
        _spread = (float(_ask) - float(_bid)) if (_bid is not None and _ask is not None) else None
        _risk = {"blocked": _spread is None or _spread > BTC_MAX_SPREAD_USD,
                 "block_reason": "BTC spread missing/too wide" if (_spread is None or _spread > BTC_MAX_SPREAD_USD) else ""}
        symbol_fetch["BTCUSD"] = (
            calculate_indicators(get_btc_candles("30m", 350)),
            calculate_indicators(get_btc_candles("1h", 350)),
            _p, _risk,
        )
    except Exception as e:
        logger.warning(f"AI BTC/USD fetch warning: {e}")

    lifecycle_events: list = []
    accepted: list = []
    with _STATE_LOCK:
        state = load_state(AI_STATE_FILE)
        state.setdefault("last_ai_bar", {})
        state.setdefault("last_ai_dir", {})
        state.setdefault("ai_attempts", {})
        state.setdefault("last_signal_num", 0)
        history = _load_ai_history()

        # evaluate open AI signals first (frees slots, sends TP/SL alerts below)
        eval_fetchers = {
            "EUR/USD": lambda: get_eurusd_5m(400),
            "GBP/USD": lambda: get_gbpusd_5m(400),
            "BTC/USD": lambda: get_btc_candles("5m", 400),
        }
        for label, fetch5 in eval_fetchers.items():
            if any(r.get("symbol") == label and r.get("auto_outcome", "OPEN") == "OPEN" for r in history):
                try:
                    lifecycle_events.extend(_evaluate_open_signals(history, fetch5(), active_symbol=label))
                except Exception as e:
                    logger.warning(f"AI {label} evaluate warning: {e}")
        _save_ai_history(history)

        open_labels = {r.get("symbol") for r in history if r.get("auto_outcome", "OPEN") == "OPEN"}
        analyzable: dict = {}
        for key, (df30, df1h, price, risk) in symbol_fetch.items():
            if risk.get("blocked") or _AI_LABELS[key] in open_labels:
                continue
            if len(df30) < 65:
                continue
            bar_close_ts = df30.index[-2] + timedelta(minutes=30)
            win_start, win_end = _AI_WINDOWS_UTC[key]
            if key != "BTCUSD" and bar_close_ts.weekday() >= 5:
                continue
            if not (win_start <= bar_close_ts.hour < win_end):
                continue
            if not should_analyze(state["last_ai_bar"].get(key), bar_close_ts, now_utc):
                # stale bars are permanently skipped so delayed wakes don't loop
                state["last_ai_bar"][key] = str(bar_close_ts)
                continue
            analyzable[key] = {"df30": df30, "df1h": df1h, "price": price, "bar_close_ts": bar_close_ts}
        save_state(state, AI_STATE_FILE)
        if not analyzable:
            logger.info("AI scan: no fresh new 30M bar to analyze.")
            for ev in lifecycle_events:
                try:
                    bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
                except Exception as e:
                    logger.warning(f"AI lifecycle alert warning: {e}")
            return

        batch_key = str(max(c["bar_close_ts"] for c in analyzable.values()))
        attempts = int(state["ai_attempts"].get(batch_key, 0))
        if attempts >= 2:
            for key, ctx in analyzable.items():
                state["last_ai_bar"][key] = str(ctx["bar_close_ts"])
            save_state(state, AI_STATE_FILE)
            logger.info(f"AI scan: batch {batch_key} exhausted retries; bars marked done.")
            return

        # Daily frames only for analyzable symbols (key swing levels for the model).
        _daily_fetchers = {
            "EURUSD": lambda: resample_ohlcv(get_eurusd_1h(1500), "1D"),
            "GBPUSD": lambda: resample_ohlcv(get_gbpusd_1h(1500), "1D"),
            "BTCUSD": lambda: resample_ohlcv(get_btc_candles("1h", 1500), "1D"),
        }
        snapshots = {}
        for key, ctx in analyzable.items():
            try:
                df_daily = _daily_fetchers[key]()
            except Exception as e:
                logger.warning(f"AI {key} daily fetch warning (key levels unavailable): {e}")
                df_daily = None
            snapshots[key] = build_snapshot(
                key, ctx["df30"], ctx["df1h"], ctx["price"], _upcoming(), now_utc=now_utc, df_daily=df_daily
            )

    # --- AI provider call OUTSIDE the lock (slow network) ---
    active_provider = "cloudflare" if (prefer_cf and has_cf) else "gemini"
    active_model = CLOUDFLARE_AI_MODEL if active_provider == "cloudflare" else AI_MODEL
    try:
        try:
            if active_provider == "cloudflare":
                payload = call_cloudflare_batch(
                    snapshots,
                    CLOUDFLARE_API_TOKEN,
                    CLOUDFLARE_ACCOUNT_ID,
                    model=CLOUDFLARE_AI_MODEL,
                    reasoning_effort=CLOUDFLARE_REASONING_EFFORT,
                )
            else:
                payload = call_gemini_batch(snapshots, GEMINI_API_KEY, model=AI_MODEL, thinking_level=AI_THINKING_LEVEL)
        except Exception as primary_exc:
            if active_provider == "cloudflare" and has_gem:
                logger.warning(f"Cloudflare AI failed ({str(primary_exc)[:160]}); falling back to Gemini ({AI_MODEL}).")
                active_provider = "gemini"
                active_model = AI_MODEL
                payload = call_gemini_batch(snapshots, GEMINI_API_KEY, model=AI_MODEL, thinking_level=AI_THINKING_LEVEL)
            else:
                raise
    except Exception as exc:
        err_txt = str(exc)[:220]
        logger.warning(f"AI ({active_provider}) call failed: {err_txt}")
        should_alert_err = False
        today_key = now_utc.strftime("%Y-%m-%d")
        with _STATE_LOCK:
            st = load_state(AI_STATE_FILE)
            st.setdefault("ai_attempts", {})
            st["ai_attempts"][batch_key] = int(st["ai_attempts"].get(batch_key, 0)) + 1
            _sync_ai_status(st, "api_error", now_utc, detail=err_txt, model=active_model)
            if st.get("last_error_alert_date") != today_key:
                st["last_error_alert_date"] = today_key
                should_alert_err = True
            save_state(st, AI_STATE_FILE)
        if should_alert_err:
            try:
                bot.send_message(
                    f"⚠️ خطای موقت موتور تستی AI ({active_model}):\n`{err_txt}`",
                    reply_markup=bot.get_main_keyboard(),
                )
            except Exception:
                pass
        if lifecycle_events:
            mark_trade_event_flag()
        for ev in lifecycle_events:
            try:
                bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
            except Exception as e:
                logger.warning(f"AI lifecycle alert warning: {e}")
        return

    vctx = {
        key: {
            "live_price": float(ctx["price"]["price"]),
            "atr30": float(ctx["df30"].iloc[-2]["atr"]) if "atr" in ctx["df30"].columns else 0.0,
            "min_confidence": AI_MIN_CONFIDENCE,
            "support_below": (snapshots.get(key, {}).get("key_levels_daily") or {}).get("nearest_support_below"),
            "resistance_above": (snapshots.get(key, {}).get("key_levels_daily") or {}).get("nearest_resistance_above"),
        }
        for key, ctx in analyzable.items()
    }
    accepted, batch_summary = validate_decisions_with_reasons(payload, vctx)

    with _STATE_LOCK:
        state = load_state(AI_STATE_FILE)
        state.setdefault("last_ai_bar", {})
        state.setdefault("last_ai_dir", {})
        state.setdefault("ai_attempts", {})
        state.setdefault("last_signal_num", 0)
        state["ai_attempts"].pop(batch_key, None)
        for key, ctx in analyzable.items():
            state["last_ai_bar"][key] = str(ctx["bar_close_ts"])
        history = _load_ai_history()
        open_labels = {r.get("symbol") for r in history if r.get("auto_outcome", "OPEN") == "OPEN"}
        sent_ai = False
        for dec in accepted:
            key, label = dec["symbol_key"], dec["symbol"]
            if label in open_labels:
                continue
            last_iso = state["last_ai_dir"].get(f"{key}:{dec['direction']}")
            if last_iso:
                try:
                    last_dt = datetime.fromisoformat(last_iso)
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    if (now_utc - last_dt).total_seconds() / 60.0 < 60:
                        continue
                except Exception:
                    pass
            ctx = analyzable[key]
            price = ctx["price"]
            if float(price["price"]) <= 0:
                continue
            next_num = int(state.get("last_signal_num", 0)) + 1
            ts_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            rec = {
                "id": hashlib.sha1(f"{label}|{ctx['bar_close_ts']}|{dec['direction']}|{dec['entry']}".encode()).hexdigest()[:12],
                "symbol": label,
                "decimals": dec["decimals"],
                "signal_num": next_num,
                "timestamp_utc": ts_iso,
                "timestamp_tehran": now_utc.astimezone(TIMEZONE).strftime("%Y-%m-%d %H:%M"),
                "strategy_name": AI_STRATEGY_NAME,
                "timeframe": "30M AI",
                "direction": dec["direction"],
                "entry": dec["entry"],
                "stop_loss": dec["stop_loss"],
                "take_profit": dec["take_profit"],
                "rr_ratio": dec["rr_ratio"],
                "win_probability": float(dec["confidence"]),
                "confidence": dec["confidence"],
                "reasons": [dec["reason"]] if dec.get("reason") else [],
                "auto_outcome": "OPEN",
                "spread_pips": round(abs(float(price.get("ask") or price["price"]) - float(price.get("bid") or price["price"])) / dec["unit"], 2),
                "commission_pips": 0.6 if dec["decimals"] >= 4 else 10.0,
                "ai_only": True,
                "ai_provider": active_provider,
                "ai_model": active_model,
            }
            msg = format_ai_signal({**rec, "unit": dec["unit"], "confidence": dec["confidence"]}, price)
            if bot.send_message(msg, reply_markup=bot.get_main_keyboard(), chat_id=target_chat_id if is_manual else None):
                state["last_signal_num"] = next_num
                state["last_ai_dir"][f"{key}:{dec['direction']}"] = now_utc.isoformat()
                history.insert(0, rec)
                open_labels.add(label)
                sent_ai = True
                logger.info(f"AI signal sent ({active_provider}): #{next_num} {label} {dec['direction']} conf={dec['confidence']}")
        _sync_ai_status(
            state,
            "ok",
            now_utc,
            detail=f"[{active_provider}] batch={batch_key} accepted={len(accepted)}",
            summary=batch_summary,
            model=active_model,
        )
        save_state(state, AI_STATE_FILE)
        _save_ai_history(history)

    if sent_ai or lifecycle_events:
        mark_trade_event_flag()
    for ev in lifecycle_events:
        try:
            bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
        except Exception as e:
            logger.warning(f"AI lifecycle alert warning: {e}")
    logger.info(f"AI scan done: batch={batch_key} analyzed={list(analyzable.keys())} accepted={len(accepted)} summary={batch_summary}")


# ── Coded BTC/USD 1H sweep engine (Stage-2 BTC search winner, RR 1:3) ────────

_BTC_SWEEP_STATE_FILE = "state_btc_sweep.json"
_BTC_SWEEP_HISTORY_FILE = "btc_sweep_history.json"


def _load_collection_with_mongo(path: str, mongo_coll: str) -> list:
    local = _load_json_list(path)
    if is_mongo_enabled():
        remote = mongo_load_collection(mongo_coll, max_docs=200)
        if remote:
            return remote
        if remote is not None and local:
            if mongo_save_collection(mongo_coll, local[-200:]):
                logger.info(f"Migrated {len(local)} local {path} records to MongoDB ({mongo_coll}).")
            return local
    return local


def _save_collection_with_mongo(path: str, mongo_coll: str, records: list) -> None:
    trimmed = (records or [])[-200:]
    _save_json_list(path, trimmed)
    if is_mongo_enabled():
        mongo_save_collection(mongo_coll, trimmed)


def _load_json_list(path: str) -> list:
    p = Path(path)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception as e:
            logger.warning(f"JSON list read warning ({path}): {e}")
    return []


def _save_json_list(path: str, records: list) -> None:
    p = Path(path)
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(records[-200:], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        logger.warning(f"JSON list save warning ({path}): {e}")


def run_btc_sweep_scan(
    bot: TelegramBot,
    is_manual: bool = False,
    target_chat_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> None:
    """Fetch BTC 1H/5M, evaluate the coded 1H liquidity-sweep (RR 1:3), alert Telegram & sync Mongo/dashboard."""
    df1h = calculate_indicators(get_btc_candles("1h", 350))
    df5m = get_btc_candles("5m", 400)
    price = get_btc_price()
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
        price, news_items, now_utc=now_utc,
        news_window_before_min=15, news_window_after_min=15,
        max_spread_alert=BTC_MAX_SPREAD_USD, pip_size=1.0, spread_digits=2,
        currencies=("USD",), block_on_warning=True,
    )
    if risk_info.get("blocked"):
        candidates, reason = [], f"ورود مسدود شد: {risk_info['block_reason']}"
        logger.info(f"BTC sweep blocked by risk guard: {risk_info['block_reason']}")
    else:
        candidates, reason = scan_btc_sweep_engine(
            df1h, live_price=price["price"], now_utc=now_utc,
            bid_price=price.get("bid"), ask_price=price.get("ask"),
        )

    lifecycle_events: list = []
    sent_any = False
    with _STATE_LOCK:
        state = load_state(_BTC_SWEEP_STATE_FILE)
        history = _load_collection_with_mongo(_BTC_SWEEP_HISTORY_FILE, "btcusd_signals")
        for rec in history:
            if isinstance(rec, dict) and rec.get("symbol") == "BTC/USD":
                rec["symbol"] = "BTCUSD"
        if history:
            try:
                lifecycle_events = _evaluate_open_signals(history, df5m, active_symbol="BTCUSD")
            except Exception as e:
                logger.warning(f"BTC sweep evaluate warning: {e}")
        has_open = any(r.get("auto_outcome", "OPEN") == "OPEN" for r in history)
        for sig in candidates:
            same_bar = bool(sig.candle_ts and state.get("last_engine_bar", {}).get(sig.strategy_name) == sig.candle_ts)
            allowed, skip_msg = (not same_bar and not has_open), ""
            if same_bar:
                skip_msg = f"تکراری برای کندل {sig.candle_ts}"
            elif has_open:
                skip_msg = "یک پوزیشن باز BTC فعال است"
            else:
                last_iso = state.get("last_dir_utc", {}).get(sig.direction)
                if last_iso:
                    try:
                        last_dt = datetime.fromisoformat(last_iso)
                        if last_dt.tzinfo is None:
                            last_dt = last_dt.replace(tzinfo=timezone.utc)
                        ref = now_utc or datetime.now(timezone.utc)
                        if (ref - last_dt).total_seconds() / 60.0 < 60:
                            allowed = False
                            skip_msg = "کول‌داون ۶۰ دقیقه‌ای"
                    except Exception:
                        pass
            if not allowed:
                if is_manual:
                    preview = "📋 پیش‌نمایش اسکن دستی (قبلاً ثبت شده)\n━━━━━━━━━━━━━━\n" + format_signal(sig, price, risk_info=risk_info)
                    bot.send_message(preview, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
                    sent_any = True
                    break
                logger.info(f"Skipped BTC sweep {sig.direction}: {skip_msg}")
                continue
            next_num = int(state.get("last_signal_num", 0)) + 1
            sig.signal_num = next_num
            msg = format_signal(sig, price, risk_info=risk_info)
            if bot.send_message(msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id if is_manual else None):
                state["last_signal_num"] = next_num
                state.setdefault("last_engine_bar", {})[sig.strategy_name] = sig.candle_ts
                state.setdefault("last_dir_utc", {})[sig.direction] = (now_utc or datetime.now(timezone.utc)).isoformat()
                ts_iso = (now_utc or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
                history.insert(0, {
                    "id": hashlib.sha1(f"BTCUSD|{sig.candle_ts}|{sig.direction}|{sig.entry}".encode()).hexdigest()[:12],
                    "symbol": "BTCUSD", "decimals": BTC_DECIMALS, "signal_num": next_num,
                    "timestamp_utc": ts_iso,
                    "timestamp_tehran": (now_utc or datetime.now(timezone.utc)).astimezone(TIMEZONE).strftime("%Y-%m-%d %H:%M"),
                    "strategy_name": sig.strategy_name, "timeframe": sig.timeframe,
                    "direction": sig.direction, "entry": sig.entry,
                    "stop_loss": sig.stop_loss, "take_profit": sig.take_profit,
                    "rr_ratio": sig.rr_ratio, "win_probability": sig.win_probability,
                    "commission_pips": 10.0,
                    "reasons": [f"{c.name}: {c.detail}" for c in sig.checks if c.passed],
                    "auto_outcome": "OPEN",
                    "spread_pips": round(abs(float(price.get("ask") or price["price"]) - float(price.get("bid") or price["price"])), 2),
                })
                has_open = True
                sent_any = True
                logger.info(f"BTC sweep signal sent: #{next_num} {sig.direction} entry={sig.entry} TP={sig.take_profit} SL={sig.stop_loss}")
                break
        save_state(state, _BTC_SWEEP_STATE_FILE)
        _save_collection_with_mongo(_BTC_SWEEP_HISTORY_FILE, "btcusd_signals", history)
        try:
            export_btcusd_dashboard_snapshot(
                price=price,
                df1h=df1h,
                df5m=df5m,
                btc_signals=history,
                reason=reason,
                risk_info=risk_info,
            )
        except Exception as e:
            logger.warning(f"BTCUSD dashboard export warning (non-fatal): {e}")

    if sent_any or lifecycle_events:
        mark_trade_event_flag()

    for ev in lifecycle_events:
        try:
            bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
        except Exception as e:
            logger.warning(f"BTC sweep lifecycle alert warning: {e}")

    if not sent_any and is_manual:
        bot.send_message(
            format_manual_status(price, df1h.iloc[-1], reason, symbol="BTC/USD", decimals=BTC_DECIMALS,
                                 engine_note="موتور کدی BTC: سویپ نقدینگی 1H با RR 1:3 (07-21 UTC)"),
            reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id,
        )
    elif not sent_any:
        logger.info(f"BTC sweep scan finished silently | {reason}")


def run_gold_pb_scan(
    bot: TelegramBot,
    is_manual: bool = False,
    target_chat_id: Optional[str] = None,
    now: Optional[datetime] = None,
    notify_manual_status: bool = False,
) -> None:
    """
    Fetch XAU/USD (1H/15M/5M) + EUR/USD (1H) and run Phase-2 verified PB_LIMIT_EUR25.
    Tracks Limit PENDING -> FILLED / EXPIRED + 23:55 Tehran intraday flat in xauusd_signals.
    """
    df1h = calculate_indicators(get_gold_1h())
    df15m = calculate_indicators(get_gold_15m())
    df5m = get_gold_5m(limit=400)
    price = get_gold_price()

    now_utc = (
        now.astimezone(timezone.utc)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=timezone.utc) if now is not None else None)
    )
    ref_utc = now_utc or datetime.now(timezone.utc)

    try:
        news_items = get_economic_calendar()
    except Exception:
        news_items = []
    risk_info = assess_market_risk(
        price,
        news_items,
        now_utc=now_utc,
        news_window_before_min=GOLD_PB_NEWS_BEFORE_MIN,
        news_window_after_min=GOLD_PB_NEWS_AFTER_MIN,
        max_spread_alert=GOLD_PB_MAX_SPREAD_USD,
        pip_size=1.0,
        spread_digits=2,
        currencies=("USD",),
        block_on_warning=True,
    )

    htf_bias = "NEUTRAL"
    htf_text = f"{GOLD_PB_STRATEGY_NAME} (RR 1:2)"
    candidates = []
    any_gold_enabled = ENABLE_GOLD_PB_SIGNALS or ENABLE_GOLD_SR_FLIP_SIGNALS or ENABLE_GOLD_MOM15_SIGNALS
    if not any_gold_enabled:
        reason = "سیگنال‌دهی طلا غیرفعال است"
    elif risk_info.get("blocked"):
        reason = f"ورود مسدود شد: {risk_info['block_reason']}"
        logger.info(f"Gold engines blocked by risk guard: {risk_info['block_reason']}")
    else:
        reason_parts = []
        if ENABLE_GOLD_PB_SIGNALS:
            try:
                eur_df1h = calculate_indicators(get_eurusd_1h())
            except Exception as eur_exc:
                logger.warning(f"Gold PB EUR/USD 1H fetch warning: {eur_exc}")
                eur_df1h = None
            pb_cands, htf_text, pb_reason = scan_gold_pb_engine(
                df15m=df15m,
                df1h=df1h,
                eur_df1h=eur_df1h,
                live_price=float(price["price"]),
                now_utc=now_utc,
            )
            candidates.extend(pb_cands)
            if pb_reason:
                reason_parts.append(pb_reason)

        df4h = None
        if ENABLE_GOLD_SR_FLIP_SIGNALS or ENABLE_GOLD_MOM15_SIGNALS:
            try:
                df4h = calculate_indicators(get_gold_4h())
            except Exception as g4_exc:
                logger.warning(f"Gold 4H fetch warning (resampling 1H fallback): {g4_exc}")
                try:
                    df4h = calculate_indicators(resample_ohlcv(df1h, "4h"))
                except Exception:
                    df4h = None

        if ENABLE_GOLD_SR_FLIP_SIGNALS:
            try:
                sr_cands, sr_reason = scan_gold_sr_flip_1h(
                    df1h=df1h,
                    df4h=df4h,
                    live_price=float(price["price"]),
                    now_utc=now_utc,
                    bid_price=price.get("bid"),
                    ask_price=price.get("ask"),
                )
                candidates.extend(sr_cands)
                if sr_reason:
                    reason_parts.append(sr_reason)
            except Exception as sr_exc:
                logger.warning(f"Gold S/R Flip 1H scan warning: {sr_exc}")

        if ENABLE_GOLD_MOM15_SIGNALS:
            try:
                spread_val = float(risk_info.get("spread") or 0.20)
                m15_cands, m15_reason = scan_gold_mom_15m(
                    df15m=df15m,
                    df4h=df4h,
                    live_price=float(price["price"]),
                    now_utc=now_utc,
                    bid_price=price.get("bid"),
                    ask_price=price.get("ask"),
                    spread_usd=spread_val,
                )
                candidates.extend(m15_cands)
                if m15_reason:
                    reason_parts.append(m15_reason)
            except Exception as m15_exc:
                logger.warning(f"Gold Momentum 15M scan warning: {m15_exc}")

        reason = " | ".join(reason_parts) if reason_parts else "منتظر ستاپ طلا"
        if candidates:
            htf_bias = "BULLISH" if candidates[0].direction == "BUY" else "BEARISH"
        elif "صعودی" in htf_text:
            htf_bias = "BULLISH"
        elif "نزولی" in htf_text:
            htf_bias = "BEARISH"

    lifecycle_events: list = []
    sent_any = False
    with _STATE_LOCK:
        state = load_state(GOLD_PB_STATE_FILE)
        history = _load_collection_with_mongo(GOLD_PB_HISTORY_FILE, "xauusd_signals")
        if history:
            try:
                lifecycle_events = _evaluate_open_signals(history, df5m, active_symbol="XAU/USD")
            except Exception as e:
                logger.warning(f"Gold PB evaluate warning: {e}")

        daily_blocked = False
        try:
            guard = assess_eurusd_portfolio_guard(
                history,
                now_utc=now_utc,
                max_same_dir_open=3,
                max_daily_loss_r=GOLD_PB_DAILY_MAX_LOSS_R,
                symbol="XAU/USD",
                commission_pips=GOLD_PB_COMMISSION_USD,
                pip_size=1.0,
            )
            daily_blocked = bool(guard.get("daily_loss_blocked"))
            if not is_manual and daily_blocked:
                candidates = []
                reason = (
                    f"سقف ضرر روزانه طلا ({guard['daily_net_r']:+.2f}R <= -{GOLD_PB_DAILY_MAX_LOSS_R:.1f}R) فعال شد"
                )
        except Exception as e:
            logger.warning(f"Gold PB guard check warning (non-fatal): {e}")

        new_records: list = []
        emitted_engines: set = set()
        for sig in candidates:
            strat_name = sig.strategy_name or GOLD_PB_STRATEGY_NAME
            if strat_name in emitted_engines:
                continue
            is_v2_engine = strat_name in (GOLD_SR_FLIP_STRATEGY_NAME, GOLD_MOM15_STRATEGY_NAME)
            engine_has_open = any(
                r.get("auto_outcome", "OPEN") == "OPEN"
                and (r.get("strategy_name") or GOLD_PB_STRATEGY_NAME) == strat_name
                for r in history
            )
            same_bar = bool(sig.candle_ts and state.get("last_engine_bar", {}).get(strat_name) == sig.candle_ts)
            if is_manual:
                allowed = not same_bar
                skip_msg = f"تکراری برای کندل {sig.candle_ts}" if same_bar else ""
            elif engine_has_open:
                allowed, skip_msg = False, f"یک پوزیشن/سفارش باز برای {strat_name} فعال است"
            elif is_v2_engine:
                cd_min = 60 if strat_name == GOLD_SR_FLIP_STRATEGY_NAME else 15
                allowed, skip_msg = can_send_gold_v2_signal(sig, state, now_utc=now_utc, cooldown_minutes=cd_min)
            else:
                allowed, skip_msg = can_send_gold_pb_signal(sig, state, now_utc=now_utc)

            if not allowed:
                if is_manual:
                    preview = "📋 پیش‌نمایش اسکن دستی (قبلاً ثبت شده)\n━━━━━━━━━━━━━━\n" + format_signal(sig, price, risk_info=risk_info)
                    bot.send_message(preview, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id)
                    sent_any = True
                    emitted_engines.add(strat_name)
                    continue
                logger.info(f"Skipped XAU/USD {strat_name} {sig.direction}: {skip_msg}")
                continue

            next_num = int(state.get("last_signal_num", 0)) + 1
            sig.signal_num = next_num
            msg = format_signal(sig, price, risk_info=risk_info)
            if bot.send_message(msg, reply_markup=bot.get_scan_inline_keyboard(), chat_id=target_chat_id if is_manual else None):
                state["last_signal_num"] = next_num
                if is_v2_engine:
                    record_gold_v2_signal(sig, state, now_utc=now_utc)
                else:
                    record_gold_pb_signal(sig, state, now_utc=now_utc)
                ts_iso = ref_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                order_type = str(getattr(sig, "order_type", "MARKET") or "MARKET").upper()
                is_limit = order_type == "LIMIT"
                spread_usd = round(abs(float(price.get("ask") or price["price"]) - float(price.get("bid") or price["price"])), 2)
                rec = {
                    "id": hashlib.sha1(f"XAU/USD|{strat_name}|{sig.candle_ts}|{sig.direction}|{sig.entry}".encode()).hexdigest()[:12],
                    "symbol": "XAU/USD",
                    "decimals": GOLD_PB_DECIMALS,
                    "signal_num": next_num,
                    "timestamp_utc": ts_iso,
                    "timestamp_tehran": ref_utc.astimezone(TIMEZONE).strftime("%Y-%m-%d %H:%M"),
                    "strategy_name": strat_name,
                    "timeframe": sig.timeframe,
                    "order_type": order_type,
                    "intraday_flat": is_limit,
                    "direction": sig.direction,
                    "entry": sig.entry,
                    "stop_loss": sig.stop_loss,
                    "take_profit": sig.take_profit,
                    "rr_ratio": sig.rr_ratio,
                    "win_probability": sig.win_probability,
                    "commission_pips": GOLD_PB_COMMISSION_USD,
                    "reasons": [f"{c.name}: {c.detail}" for c in sig.checks if c.passed],
                    "auto_outcome": "OPEN",
                    "spread_pips": spread_usd,
                }
                if is_limit:
                    exp_iso = (ref_utc + timedelta(minutes=GOLD_PB_MAX_WAIT_MIN)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    rec["limit_status"] = "PENDING"
                    rec["expires_utc"] = exp_iso
                history.insert(0, rec)
                new_records.append(rec)
                emitted_engines.add(strat_name)
                sent_any = True
                logger.info(
                    f"XAU/USD Signal triggered: #{next_num} [{strat_name}] {sig.direction} {order_type}={sig.entry} "
                    f"TP={sig.take_profit} SL={sig.stop_loss}"
                )

        save_state(state, GOLD_PB_STATE_FILE)
        _save_collection_with_mongo(GOLD_PB_HISTORY_FILE, "xauusd_signals", history)
        try:
            export_xauusd_dashboard_snapshot(
                price=price,
                df1h=df1h,
                df15m=df15m,
                df5m=df5m,
                xau_signals=history,
                htf_bias=htf_bias,
                htf_text=htf_text,
                reason=reason,
                risk_info=risk_info,
            )
        except Exception as e:
            logger.warning(f"XAU/USD dashboard export warning (non-fatal): {e}")

    # Do NOT send BE@1R alerts for Gold PB_LIMIT_EUR25 (backtest has no SL-to-BE move)
    alert_events = [ev for ev in lifecycle_events if ev.get("type") != "BREAKEVEN_1R"]
    if sent_any or alert_events:
        mark_trade_event_flag()

    for ev in alert_events:
        try:
            bot.send_message(format_lifecycle_event(ev), reply_markup=bot.get_main_keyboard())
        except Exception as e:
            logger.warning(f"XAU/USD lifecycle alert warning: {e}")

    if not sent_any and is_manual and notify_manual_status:
        bot.send_message(
            format_manual_status(
                price, df1h.iloc[-1], reason, htf_bias=htf_text,
                symbol="XAU/USD", decimals=GOLD_PB_DECIMALS,
                engine_note=f"بخش مجزا: {GOLD_PB_STRATEGY_NAME} (15M Limit | 07-09 & 11-17 UTC | RR 1:2)",
            ),
            reply_markup=bot.get_scan_inline_keyboard(),
            chat_id=target_chat_id,
        )
    elif not sent_any:
        logger.info(f"XAU/USD PB_LIMIT_EUR25 scan finished silently | {htf_text} | {reason}")
