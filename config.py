import os
from pathlib import Path
import pytz


def _load_dotenv(env_path: Path = Path(__file__).resolve().parent / ".env") -> None:
    """Load key=value pairs from a local .env file if present (without overriding existing env vars)."""
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and val:
                os.environ.setdefault(key, val)
    except OSError:
        pass


_load_dotenv()

# ===== Telegram (Environment Variables / .env / GitHub Secrets ONLY) =====
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
_raw_chats = os.getenv("TELEGRAM_CHAT_ID", "")
TELEGRAM_CHAT_IDS = list(dict.fromkeys(
    [c.strip() for c in _raw_chats.split(",") if c.strip()]
))
TELEGRAM_CHAT_ID = TELEGRAM_CHAT_IDS[0] if TELEGRAM_CHAT_IDS else ""


def validate_telegram_config() -> tuple[str, list[str]]:
    """Ensure Telegram credentials are configured via environment variables."""
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN تنظیم نشده است! لطفاً آن را در متغیر محیطی (.env یا GitHub Secrets) تنظیم کنید."
        )
    if not TELEGRAM_CHAT_IDS:
        raise RuntimeError(
            "TELEGRAM_CHAT_ID تنظیم نشده است! لطفاً حداقل یک Chat ID در متغیر محیطی (.env یا GitHub Secrets) تنظیم کنید."
        )
    return TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS

# ===== MongoDB Atlas (optional persistent cloud store via MONGODB_URI) =====
MONGODB_URI = os.getenv("MONGODB_URI", "").strip()
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "trading_bot").strip() or "trading_bot"

# ===== Gold legacy multi-engine (disabled; replaced by calibrated PB_LIMIT_EUR25 below) =====
GOLD_SYMBOL = "OANDA:XAUUSD"
ENABLE_GOLD_SIGNALS = os.getenv("ENABLE_GOLD_SIGNALS", "false").strip().lower() in (
    "1", "true", "yes", "on"
)

# ===== Gold Phase-2 Verified Engine: PB_LIMIT_EUR25 (M15 EMA20 Limit + H1 ADX>=25 + EUR H1 Confirm) =====
ENABLE_GOLD_PB_SIGNALS = os.getenv("ENABLE_GOLD_PB_SIGNALS", "true").strip().lower() in (
    "1", "true", "yes", "on"
)
GOLD_PB_STRATEGY_NAME      = "پولبک لیمیت طلا (EUR-Confirm)"
GOLD_PB_DECIMALS           = 2
GOLD_PB_MAX_SPREAD_USD     = 0.60   # Block wide rollover/news spread spikes on XAU/USD
GOLD_PB_COMMISSION_USD     = 0.07   # ~$7.00 round-turn per 1.00 lot ($0.07 per 0.01 lot / oz)
GOLD_PB_MIN_ADX            = 25.0   # Gold H1 ADX floor
GOLD_PB_RR_RATIO           = 2.0    # Nominal R:R (backtest EffRR ~1.82)
GOLD_PB_MAX_WAIT_MIN       = 30     # Limit order expiration: 6 x 5M bars (30 minutes)
GOLD_PB_DAILY_MAX_LOSS_R   = 2.0
GOLD_PB_NEWS_BEFORE_MIN    = 15
GOLD_PB_NEWS_AFTER_MIN     = 15
GOLD_PB_STATE_FILE         = "state_xauusd.json"
GOLD_PB_HISTORY_FILE       = "xauusd_history.json"

# ===== Gold Trendo-Verified Engines: Candidate #1 (1H S/R Flip + 4H EMA50) & Candidate #2 (15M Momentum PB) =====
ENABLE_GOLD_SR_FLIP_SIGNALS = os.getenv("ENABLE_GOLD_SR_FLIP_SIGNALS", "true").strip().lower() in (
    "1", "true", "yes", "on"
)
GOLD_SR_FLIP_STRATEGY_NAME  = "شکست و پولبک S/R Flip طلا (1H)"
GOLD_SR_FLIP_RR_RATIO       = 3.0
GOLD_SR_FLIP_MIN_ADX        = 20.0

ENABLE_GOLD_MOM15_SIGNALS   = os.getenv("ENABLE_GOLD_MOM15_SIGNALS", "true").strip().lower() in (
    "1", "true", "yes", "on"
)
GOLD_MOM15_STRATEGY_NAME    = "پولبک مومنتوم طلا (15M)"
GOLD_MOM15_RR_RATIO         = 2.5
GOLD_MOM15_MIN_ADX          = 20.0

# ===== EUR/USD (Trendo ECN calibrated) =====
EURUSD_BROKER_NAME         = "Trendo ECN"
EURUSD_SYMBOL              = "PEPPERSTONE:EURUSD"
ENABLE_EURUSD_SIGNALS      = os.getenv("ENABLE_EURUSD_SIGNALS", "true").strip().lower() in (
    "1", "true", "yes", "on"
)
EURUSD_PIP                 = 0.0001
EURUSD_DECIMALS            = 5
EURUSD_UTC_START_HOUR      = 7     # 07:00 UTC (London Open)
EURUSD_UTC_END_HOUR        = 16    # Last entry before 16:00 UTC (NY morning/overlap)
EURUSD_BREAKOUT_END_HOUR   = 11    # 30M Asian Breakout restricted to 07:00-11:00 UTC
EURUSD_DEDUP_MINUTES       = 45    # Min gap between same-direction EUR/USD signals (stops wave stacking)
EURUSD_MAX_SPREAD_PIPS     = 1.5   # Block entries when raw spread > 1.5 pips (Trendo ECN normal 0.0-0.3)
EURUSD_COMMISSION_USD_LOT  = 6.0   # Trendo ECN commission: $6.00 round-turn per 1.00 lot ($0.06 per 0.01 lot)
EURUSD_COMMISSION_PIPS     = 0.6   # 0.6 pips round-turn commission equivalent on EUR/USD
EURUSD_STOP_LEVEL_PIPS     = 1.0   # Trendo minimum SL/TP distance (0.0001)
EURUSD_DAILY_MAX_LOSS_R    = 2.0   # Stop new auto entries for the day after -2.0R net realized loss
EURUSD_MAX_SAME_DIR_OPEN   = 1     # Max concurrent open EUR/USD positions per direction
EURUSD_NEWS_BEFORE_MIN     = 15    # Block entries 15m before High-impact EUR/USD news
EURUSD_NEWS_AFTER_MIN      = 15    # Block entries 15m after High-impact EUR/USD news
EURUSD_STATE_FILE          = "state_eurusd.json"

# ===== GBP/USD — استراتژی زن خیانتکار (1H BB/KC Squeeze Breakout, Trendo ECN) =====
GBPUSD_SYMBOL              = "PEPPERSTONE:GBPUSD"
GBPUSD_STRATEGY_NAME       = "استراتژی زن خیانتکار"
ENABLE_GBPUSD_SIGNALS      = os.getenv("ENABLE_GBPUSD_SIGNALS", "true").strip().lower() in (
    "1", "true", "yes", "on"
)
GBPUSD_PIP                 = 0.0001
GBPUSD_DECIMALS            = 5
GBPUSD_UTC_START_HOUR      = 7     # 07:00 UTC
GBPUSD_UTC_END_HOUR        = 17    # 17:00 UTC
GBPUSD_DEDUP_MINUTES       = 60    # Min 1h gap per direction (matches 1H bar)
GBPUSD_MAX_SPREAD_PIPS     = 1.8   # Block entries when raw spread > 1.8 pips (Trendo ECN)
GBPUSD_COMMISSION_PIPS     = 0.6   # $6.00/lot round-turn
GBPUSD_MIN_SL_PIPS         = 10.0
GBPUSD_MAX_SL_PIPS         = 25.0  # 1H model SL cap (avg ~20.7p ≈ $6.20 at 0.03 lot)
GBPUSD_RR_RATIO            = 1.6
GBPUSD_DAILY_MAX_LOSS_R    = 2.0
GBPUSD_MAX_SAME_DIR_OPEN   = 1
GBPUSD_NEWS_BEFORE_MIN     = 15
GBPUSD_NEWS_AFTER_MIN      = 15
GBPUSD_STATE_FILE          = "state_gbpusd.json"

# ===== AI Price-Action test engine (Cloudflare Workers AI / Gemini fallback) =====
# Auto-selects Cloudflare when CLOUDFLARE_API_TOKEN & CLOUDFLARE_ACCOUNT_ID are set (unless AI_PROVIDER=gemini).
ENABLE_AI_SIGNALS = os.getenv("ENABLE_AI_SIGNALS", "true").strip().lower() in ("1", "true", "yes", "on")
AI_PROVIDER = os.getenv("AI_PROVIDER", "").strip().lower()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
AI_MODEL = os.getenv("AI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
AI_THINKING_LEVEL = os.getenv("AI_THINKING_LEVEL", "low").strip().lower() or "low"
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_AI_MODEL = os.getenv("CLOUDFLARE_AI_MODEL", "@cf/qwen/qwen3.8-27b").strip() or "@cf/qwen/qwen3.8-27b"
CLOUDFLARE_REASONING_EFFORT = os.getenv("CLOUDFLARE_REASONING_EFFORT", "low").strip().lower() or "low"
AI_MIN_CONFIDENCE = 60            # drop AI decisions below this confidence (0-100)
AI_STATE_FILE = "state_ai.json"
AI_HISTORY_FILE = "ai_history.json"
BTC_DECIMALS = 2
BTC_MAX_SPREAD_USD = 15.0         # Trendo btcusd guard (mirrors indices_bot config)

# ===== Timezone =====
TIMEZONE = pytz.timezone("Asia/Tehran")

# ===== Active hours (Tehran time) =====
START_HOUR = 10   # 10:00 AM
END_HOUR   = 24   # 12:00 AM

# ===== Indicator params =====
EMA_FAST   = 20
EMA_MID    = 50
EMA_SLOW   = 200

RSI_PERIOD     = 14
RSI_OVERSOLD   = 35
RSI_OVERBOUGHT = 65

MACD_FAST   = 12
MACD_SLOW   = 26
MACD_SIGNAL = 9

BB_PERIOD = 20
BB_STD    = 2.0

ATR_PERIOD = 14
ADX_PERIOD = 14

STOCH_PERIOD = 14
STOCH_SMOOTH = 3

# ===== Signal quality filters =====
MIN_CONFLUENCE   = 6        # out of 8 indicators for 1H macro
MIN_RR_RATIO     = 2.0      # minimum Risk:Reward for 1H macro
ADX_TREND_MIN    = 20       # ADX below this = choppy market for 1H macro
ATR_SL_MULT      = 1.8      # stop loss = ATR * this multiplier (backtested optimal)
DEDUP_MINUTES    = 120      # min gap between same-direction signals across engines
STATE_FILE       = "state.json"

# ===== Scan interval =====
SCAN_MINUTES = 5            # scan every 5 minutes
