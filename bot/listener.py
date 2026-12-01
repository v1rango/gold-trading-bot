"""
Telegram Updates Listener (Long-Polling).
Listens for button clicks and commands from the user in real-time.
"""
import threading
import time
import requests
import logging
from typing import Callable, Optional, Union, List

from bot.telegram_bot import redact_secrets
from config import ENABLE_EURUSD_SIGNALS, ENABLE_GOLD_SIGNALS


logger = logging.getLogger("listener")


def start_listener(token: str, chat_ids: Union[str, List[str]],
                   on_scan_request: Callable, on_summary_request: Callable,
                   on_weekly_report: Optional[Callable] = None):
    """
    Continuous polling loop for incoming Telegram buttons and messages.
    Runs in a dedicated background thread and supports multiple authorized users.
    """
    allowed_ids = (
        {c.strip() for c in chat_ids.split(",") if c.strip()}
        if isinstance(chat_ids, str)
        else {str(c).strip() for c in chat_ids if str(c).strip()}
    )
    base_url = f"https://api.telegram.org/bot{token}"
    offset = None
    logger.info(f"Telegram interactive listener started for chats {sorted(allowed_ids)}")

    while True:
        try:
            params = {"timeout": 20}
            if offset is not None:
                params["offset"] = offset

            resp = requests.get(f"{base_url}/getUpdates", params=params, timeout=25)
            if resp.status_code != 200:
                logger.warning(f"getUpdates returned HTTP {resp.status_code}")
                time.sleep(3)
                continue

            data = resp.json()
            if not data.get("ok"):
                logger.warning("getUpdates returned ok=false")
                time.sleep(2)
                continue

            for update in data.get("result", []):
                offset = update["update_id"] + 1

                # 1. Handle Inline Button Click
                if "callback_query" in update:
                    cb = update["callback_query"]
                    cb_id = cb.get("id")
                    data_val = cb.get("data")
                    sender_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))

                    if sender_id not in allowed_ids:
                        continue

                    try:
                        requests.post(f"{base_url}/answerCallbackQuery", json={"callback_query_id": cb_id, "text": "در حال اسکن بازار..."}, timeout=10)
                    except Exception:
                        pass

                    if data_val == "scan_now":
                        threading.Thread(
                            target=on_scan_request,
                            kwargs={"is_manual": True, "target_chat_id": sender_id},
                            daemon=True,
                        ).start()

                # 2. Handle Text Messages & Bottom Keyboard Buttons
                elif "message" in update:
                    msg = update["message"]
                    sender_id = str(msg.get("chat", {}).get("id"))
                    text = msg.get("text", "").strip()

                    if sender_id not in allowed_ids:
                        continue

                    if text in ("🔍 همین الان اسکن کن (EUR/USD)", "🔍 همین الان اسکن کن (طلا)", "/scan", "اسکن"):
                        logger.info(f"Received manual scan request from {sender_id}")
                        threading.Thread(
                            target=on_scan_request,
                            kwargs={"is_manual": True, "target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("📊 خلاصه وضعیت بازار", "/summary"):
                        logger.info(f"Received summary request from {sender_id}")
                        threading.Thread(
                            target=on_summary_request,
                            kwargs={"target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("📈 گزارش هفتگی", "/report", "/weekly") and on_weekly_report is not None:
                        logger.info(f"Received weekly report request from {sender_id}")
                        threading.Thread(
                            target=on_weekly_report,
                            kwargs={"target_chat_id": sender_id},
                            daemon=True,
                        ).start()
                    elif text in ("/start", "ℹ️ راهنما", "/help"):
                        is_fx_only = ENABLE_EURUSD_SIGNALS and not ENABLE_GOLD_SIGNALS
                        scan_btn = "🔍 همین الان اسکن کن (EUR/USD)" if is_fx_only else "🔍 همین الان اسکن کن (طلا)"
                        welcome_text = (
                            "👋 *به ربات سیگنال یورو/دلار (EUR/USD) خوش آمدید!*\n"
                            "────────────────────\n"
                            "این ربات در سشن‌های فعال لندن و نیویورک هر ۵ دقیقه بازار EUR/USD را با ۲ موتور هم‌راستا با روند H1 و VWAP اسکن می‌کند.\n\n"
                            "🔘 *دکمه‌ها:*\n"
                            f"• *{scan_btn}* — وضعیت لحظه‌ای و سیگنال فوری\n"
                            "• *📊 خلاصه وضعیت بازار* — تغییرات ۲۴ ساعته و اخبار مهم\n"
                            "• *📈 گزارش هفتگی* — تعداد تارگت/استاپ و سود دلاری لات `0.01/0.02/0.03`"
                            if is_fx_only
                            else "👋 *به ربات سیگنال خوش آمدید!*"
                        )
                        payload = {
                            "chat_id": sender_id,
                            "text": welcome_text,
                            "parse_mode": "Markdown",
                            "reply_markup": {
                                "keyboard": [
                                    [{"text": scan_btn}],
                                    [{"text": "📊 خلاصه وضعیت بازار"}, {"text": "📈 گزارش هفتگی"}],
                                    [{"text": "ℹ️ راهنما"}],
                                ],
                                "resize_keyboard": True,
                                "persistent": True
                            }
                        }
                        requests.post(f"{base_url}/sendMessage", json=payload, timeout=10)

        except Exception as e:
            logger.warning(f"Listener error (will retry): {redact_secrets(e, token)}")
            time.sleep(3)
