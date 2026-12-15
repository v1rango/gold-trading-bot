from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from bot.formatter import format_daily_summary, format_lifecycle_event, format_manual_status, format_signal
from bot.telegram_bot import TelegramBot, redact_secrets
import data.dashboard_export as dashboard_export
import data.gold as gold_data
import data.news as news_data
import scan_once
from strategies.backtester import _closed_slice_with_forming_tail, format_backtest_report, run_backtest
from strategies.multi_engine import can_send_signal, get_htf_bias, load_state, record_signal, save_state
from strategies.risk_guard import assess_market_risk
import strategies.scan_runner as scan_runner
from strategies.signals import Check, TradingSignal, generate_signal


def _make_ohlcv_df(
    rows: int = 230,
    start_utc: str = "2026-11-20 00:00:00",
    freq: str = "1h",
    base_price: float = 3500.0,
    step: float = 1.0,
) -> pd.DataFrame:
    idx = pd.date_range(start=start_utc, periods=rows, freq=freq)
    closes = np.array([base_price + i * step for i in range(rows)], dtype=float)
    opens = closes - (0.5 if step >= 0 else -0.5)
    highs = np.maximum(opens, closes) + 2.0
    lows = np.minimum(opens, closes) - 2.0
    return pd.DataFrame(
        {
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": np.full(rows, 100.0),
        },
        index=idx,
    )


def _make_indicator_df(rows: int = 215, freq: str = "1h", bullish: bool = True) -> pd.DataFrame:
    idx = pd.date_range("2026-11-10 00:00:00", periods=rows, freq=freq)
    df = pd.DataFrame(index=idx)
    if bullish:
        df["open"] = 3590.0
        df["close"] = 3600.0
        df["high"] = 3605.0
        df["low"] = 3585.0
        df["ema_20"] = 3580.0
        df["ema_50"] = 3550.0
        df["ema_200"] = 3500.0
        df["rsi"] = 48.0
        df["rsi_7"] = 46.0
        df["macd"] = 3.0
        df["macd_signal"] = 2.0
        df["macd_hist"] = 1.0
        df["bb_upper"] = 3630.0
        df["bb_middle"] = 3605.0
        df["bb_lower"] = 3580.0
        df["bb_pct"] = 0.30
        df["atr"] = 10.0
        df["adx"] = 28.0
        df["adx_pos"] = 30.0
        df["adx_neg"] = 14.0
        df["stoch_k"] = 0.15
        df["stoch_d"] = 0.18
        df["osc_k"] = 30.0
        df["osc_d"] = 25.0
    else:
        df["open"] = 3410.0
        df["close"] = 3400.0
        df["high"] = 3415.0
        df["low"] = 3395.0
        df["ema_20"] = 3420.0
        df["ema_50"] = 3450.0
        df["ema_200"] = 3500.0
        df["rsi"] = 52.0
        df["rsi_7"] = 54.0
        df["macd"] = -3.0
        df["macd_signal"] = -2.0
        df["macd_hist"] = -1.0
        df["bb_upper"] = 3420.0
        df["bb_middle"] = 3395.0
        df["bb_lower"] = 3370.0
        df["bb_pct"] = 0.70
        df["atr"] = 10.0
        df["adx"] = 28.0
        df["adx_pos"] = 14.0
        df["adx_neg"] = 30.0
        df["stoch_k"] = 0.85
        df["stoch_d"] = 0.82
        df["osc_k"] = 70.0
        df["osc_d"] = 75.0
    return df


# ── 1. get_htf_bias & scan_runner HTF mapping ────────────────────────────────


def test_get_htf_bias_bullish_bearish_neutral_and_closed_candle():
    df4h_bull = _make_indicator_df(210, "4h", bullish=True)
    df1h_bull = _make_indicator_df(210, "1h", bullish=True)
    # Corrupt unclosed bar iloc[-1]; closed bar iloc[-2] must stay bullish
    df4h_bull.iloc[-1, df4h_bull.columns.get_loc("close")] = 3000.0
    df1h_bull.iloc[-1, df1h_bull.columns.get_loc("close")] = 3000.0

    direction, text = get_htf_bias(df4h_bull, df1h_bull)
    assert direction == "BUY"
    assert "صعودی" in text

    df4h_bear = _make_indicator_df(210, "4h", bullish=False)
    df1h_bear = _make_indicator_df(210, "1h", bullish=False)
    direction, text = get_htf_bias(df4h_bear, df1h_bear)
    assert direction == "SELL"
    assert "نزولی" in text

    # Misaligned 4H bull vs 1H bear
    direction, text = get_htf_bias(df4h_bull, df1h_bear)
    assert direction is None
    assert "ناهماهنگ" in text

    # Short dataframe
    direction, _ = get_htf_bias(df4h_bull.iloc[:100], df1h_bull)
    assert direction is None


def test_scan_runner_passes_normalized_htf_bias_and_df30m(monkeypatch, tmp_path):
    df4h = _make_indicator_df(210, "4h", bullish=False)
    df1h = _make_indicator_df(210, "1h", bullish=False)
    df30 = _make_indicator_df(60, "30min", bullish=False)
    df15 = _make_indicator_df(210, "15min", bullish=False)
    df5 = _make_indicator_df(60, "5min", bullish=False)

    monkeypatch.setattr(scan_runner, "get_gold_4h", lambda: df4h)
    monkeypatch.setattr(scan_runner, "get_gold_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_gold_30m", lambda: df30)
    monkeypatch.setattr(scan_runner, "get_gold_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda: df5)
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": 3400.0, "change_24h": -0.5, "source": "TEST"})
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda df: df)
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])
    monkeypatch.setattr(scan_runner, "scan_all_engines", lambda *a, **kw: ([], "روند کلان 4H+1H: نزولی هم‌راستا 🔴", "ok"))

    captured = {}

    def fake_export(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(scan_runner, "export_dashboard_snapshot", fake_export)
    monkeypatch.setattr(scan_runner, "save_state", lambda s: None)

    bot = MagicMock(spec=TelegramBot)
    scan_runner.run_gold_scan(bot, is_manual=False, state={})

    assert captured["htf_bias"] == "BEARISH"
    assert "نزولی" in captured["htf_text"]
    assert captured["df30m"] is df30


# ── 2. multi_engine dedup & cooldown ─────────────────────────────────────────


def test_multi_engine_dedup_and_cooldown(tmp_path):
    state_file = tmp_path / "state.json"
    state = load_state(str(state_file))
    t0 = datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc)

    sig1 = TradingSignal(
        direction="BUY",
        entry=3500.0,
        stop_loss=3485.0,
        take_profit=3530.0,
        rr_ratio=2.0,
        win_probability=65.0,
        checks=[Check("c1", True, "ok")],
        confluence=1,
        total_checks=1,
        strategy_name="اسنایپر پولبک (15M)",
        candle_ts="2026-11-26 09:45:00",
    )

    ok, _ = can_send_signal(sig1, state, now_utc=t0)
    assert ok is True
    record_signal(sig1, state, now_utc=t0)
    save_state(state, str(state_file))

    reloaded = load_state(str(state_file))

    # Same candle_ts + same engine -> blocked
    ok, reason = can_send_signal(sig1, reloaded, now_utc=t0 + timedelta(minutes=5))
    assert ok is False
    assert "تکراری" in reason

    # Different engine, same direction within 120m -> blocked by cooldown
    sig_other_engine = TradingSignal(
        direction="BUY",
        entry=3501.0,
        stop_loss=3486.0,
        take_profit=3531.0,
        rr_ratio=2.0,
        win_probability=65.0,
        strategy_name="اسکالپ دقیق (5M)",
        candle_ts="2026-11-26 09:55:00",
    )
    ok, reason = can_send_signal(sig_other_engine, reloaded, now_utc=t0 + timedelta(minutes=60))
    assert ok is False
    assert "کول‌داون" in reason

    # Opposite direction within 120m -> allowed
    sig_sell = TradingSignal(
        direction="SELL",
        entry=3501.0,
        stop_loss=3516.0,
        take_profit=3471.0,
        rr_ratio=2.0,
        win_probability=65.0,
        strategy_name="اسکالپ دقیق (5M)",
        candle_ts="2026-11-26 09:55:00",
    )
    ok, _ = can_send_signal(sig_sell, reloaded, now_utc=t0 + timedelta(minutes=30))
    assert ok is True

    # Same direction after >= 120m -> allowed
    ok, _ = can_send_signal(sig_other_engine, reloaded, now_utc=t0 + timedelta(minutes=config.DEDUP_MINUTES))
    assert ok is True


# ── 3. signals.py closed-candle evaluation ───────────────────────────────────


def test_1h_macro_uses_closed_candles_and_ignores_forming_bar():
    df4h = _make_indicator_df(210, "4h", bullish=True)
    df1h = _make_indicator_df(210, "1h", bullish=True)
    df30 = _make_indicator_df(210, "30min", bullish=True)

    # Make forming bar (iloc[-1]) look terrible (low ADX, bearish EMA)
    df1h.iloc[-1, df1h.columns.get_loc("adx")] = 5.0
    df1h.iloc[-1, df1h.columns.get_loc("ema_20")] = 3000.0
    df4h.iloc[-1, df4h.columns.get_loc("close")] = 3000.0
    df30.iloc[-1, df30.columns.get_loc("rsi")] = 90.0

    sig = generate_signal(df4h, df1h, df30, current_price=3600.0)
    assert sig.direction == "BUY"

    # Now mutate closed bar (iloc[-2]) ADX < 20 -> must filter out
    df1h.iloc[-2, df1h.columns.get_loc("adx")] = 12.0
    sig_filtered = generate_signal(df4h, df1h, df30, current_price=3600.0)
    assert sig_filtered.direction == "NONE"
    assert "ADX" in sig_filtered.skip_reason


# ── 4. data/gold.py yfinance UTC conversion & dedup ──────────────────────────


def test_fetch_yf_candles_converts_tz_to_utc_and_deduplicates(monkeypatch):
    ny_idx = pd.DatetimeIndex(
        [
            "2026-11-26 09:00:00-05:00",
            "2026-11-26 09:00:00-05:00",  # duplicate
            "2026-11-26 10:00:00-05:00",
        ]
    )
    raw_df = pd.DataFrame(
        {
            "Open": [3500.0, 3500.0, 3510.0],
            "High": [3505.0, 3506.0, 3515.0],
            "Low": [3495.0, 3494.0, 3505.0],
            "Close": [3502.0, 3504.0, 3512.0],
            "Volume": [10.0, 12.0, 15.0],
        },
        index=ny_idx,
    )

    class FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol

        def history(self, period, interval):
            return raw_df

    monkeypatch.setattr(gold_data.yf, "Ticker", FakeTicker)
    df = gold_data._fetch_yf_candles("1h", "5d")

    assert df.index.tz is None
    assert len(df) == 2
    assert list(df.index) == [pd.Timestamp("2026-11-26 14:00:00"), pd.Timestamp("2026-11-26 15:00:00")]
    assert df.iloc[0]["close"] == 3504.0  # kept last duplicate


# ── 5. dashboard_export._evaluate_open_signals & refresh_dashboard_from_cache


def test_evaluate_open_signals_ignores_pre_entry_5m_bars():
    idx = pd.DatetimeIndex(
        [
            "2026-11-26 10:00:00",  # BEFORE signal emitted at 10:04:30 -> must be ignored!
            "2026-11-26 10:05:00",  # starts AFTER 10:04:30 -> evaluated
            "2026-11-26 10:10:00",
        ]
    )
    df5m = pd.DataFrame(
        {
            "open": [3500.0, 3501.0, 3510.0],
            "high": [3502.0, 3512.0, 3535.0],
            "low": [3470.0, 3498.0, 3508.0],  # 10:00 bar dipped to 3470 (< SL 3485)!
            "close": [3501.0, 3510.0, 3530.0],
        },
        index=idx,
    )

    signals = [
        {
            "id": "sig_test_1",
            "timestamp_utc": "2026-11-26T10:04:30Z",
            "direction": "BUY",
            "entry": 3500.0,
            "stop_loss": 3485.0,
            "take_profit": 3530.0,
            "auto_outcome": "OPEN",
        }
    ]

    dashboard_export._evaluate_open_signals(signals, df5m)
    assert signals[0]["auto_outcome"] == "TP_HIT"

    # Also ensure a bar opening at 10:05:00 is ignored when signal is emitted at 10:05:15
    signals2 = [
        {
            "id": "sig_test_2",
            "timestamp_utc": "2026-11-26T10:05:15Z",
            "direction": "BUY",
            "entry": 3510.0,
            "stop_loss": 3500.0,
            "take_profit": 3550.0,
            "auto_outcome": "OPEN",
        }
    ]
    df5m_only_current = df5m.iloc[:2]  # 10:00 and 10:05 (low=3498 <= SL 3500)
    dashboard_export._evaluate_open_signals(signals2, df5m_only_current)
    assert signals2[0]["auto_outcome"] == "OPEN"


def test_dashboard_export_30m_and_refresh_updates_timestamps(monkeypatch, tmp_path):
    hist_path = tmp_path / "dashboard_history.json"
    out_path = tmp_path / "dashboard_data.json"
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)

    sample_news = [
        {
            "title": "Core PCE",
            "country": "USD",
            "impact": "High",
            "date_utc": "2026-11-26T13:30:00Z",
            "tehran_date": "2026-11-26",
            "tehran_time": "17:00",
            "is_today": True,
            "is_past": False,
            "forecast": "0.3%",
            "previous": "0.3%",
            "actual": "",
        }
    ]
    monkeypatch.setattr(dashboard_export, "_fetch_economic_news", lambda existing=None: sample_news)

    df30m = _make_indicator_df(50, "30min", bullish=True)
    dashboard_export.export_dashboard_snapshot(
        price={"price": 3600.0, "change_24h": 0.4, "source": "OANDA:XAUUSD"},
        df30m=df30m,
        htf_bias="BULLISH",
        htf_text="صعودی",
        reason_1h="ok",
    )

    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert exported["market"]["htf_bias"] == "BULLISH"
    assert exported["market"]["indicators_30m"]["rsi"] == 48.0

    # Refresh cache without new price & same news -> returns False, still syncs history timestamps
    changed = dashboard_export.refresh_dashboard_from_cache()
    assert changed is False
    saved_hist = json.loads(hist_path.read_text(encoding="utf-8"))
    assert saved_hist["news_updated_utc"]
    assert saved_hist["updated_at_tehran"]

    # Refresh with explicit price -> returns True
    changed_with_price = dashboard_export.refresh_dashboard_from_cache({"price": 3605.0})
    assert changed_with_price is True


# ── 6. scan_once.py state dedup & config security ────────────────────────────


def test_scan_once_wakeup_disabled_and_sleep_dedup(monkeypatch, tmp_path):
    state_path = tmp_path / "state.json"
    hist_path = tmp_path / "dash_hist.json"
    hist_path.write_text(json.dumps({"signals": [], "news": []}), encoding="utf-8")

    def _load(path=None):
        return load_state(str(state_path))

    def _save(st, path=None):
        save_state(st, str(state_path))

    monkeypatch.setattr(scan_once, "ENABLE_GOLD_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_EURUSD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "ENABLE_GBPUSD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "load_state", _load)
    monkeypatch.setattr(scan_once, "save_state", _save)
    monkeypatch.setattr(scan_runner, "load_state", _load)
    monkeypatch.setattr(scan_runner, "save_state", _save)
    monkeypatch.setattr(scan_once, "get_gold_price", lambda: {"price": 3500.0, "change_24h": 0.1, "source": "TEST"})
    monkeypatch.setattr(scan_once, "get_gold_5m", lambda limit=1500: pd.DataFrame())
    monkeypatch.setattr(scan_once, "refresh_dashboard_from_cache", lambda price=None: bool(price))
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))

    bot = MagicMock(spec=TelegramBot)
    bot.send_message.return_value = True
    bot.get_main_keyboard.return_value = {}

    # 1) Sleep dedup across midnight: 19:49 Dec 2 and 00:05 Dec 3 share trading session 2026-12-02
    dec2_evening = config.TIMEZONE.localize(datetime(2026, 12, 2, 19, 49))
    state = _load()
    sent1, deploy1 = scan_once.send_sleep_if_needed(bot, state, now=dec2_evening)
    assert sent1 is True and deploy1 is True
    assert bot.send_message.call_count == 1
    assert "02 Dec 2026" in bot.send_message.call_args_list[0][0][0]

    dec3_midnight = config.TIMEZONE.localize(datetime(2026, 12, 3, 0, 5))
    sent2, deploy2 = scan_once.send_sleep_if_needed(bot, _load(), now=dec3_midnight)
    assert sent2 is False and deploy2 is False
    assert bot.send_message.call_count == 1

    # 2) Wakeup is disabled: 10:05 AM scan must NOT send any wakeup message
    thursday_morning = config.TIMEZONE.localize(datetime(2026, 12, 3, 10, 5))
    assert scan_once.should_send_wakeup(_load(), now=thursday_morning) is False

    df4h = _make_indicator_df(210, "4h", bullish=True)
    df1h = _make_indicator_df(210, "1h", bullish=True)
    df30 = _make_indicator_df(60, "30min", bullish=True)
    df15 = _make_indicator_df(210, "15min", bullish=True)
    df5 = _make_indicator_df(60, "5min", bullish=True)
    monkeypatch.setattr(scan_runner, "get_gold_4h", lambda: df4h)
    monkeypatch.setattr(scan_runner, "get_gold_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_gold_30m", lambda: df30)
    monkeypatch.setattr(scan_runner, "get_gold_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda: df5)
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": 3600.0, "change_24h": 0.2, "source": "TEST"})
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda df: df)
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])
    monkeypatch.setattr(scan_runner, "scan_all_engines", lambda *a, **kw: ([], "خنثی", "ok"))
    monkeypatch.setattr(scan_runner, "export_dashboard_snapshot", lambda **kw: None)
    monkeypatch.setattr(scan_once, "run_btc_sweep_scan", lambda *a, **kw: None)

    scan_once._run_auto_mode(bot, now=thursday_morning)
    assert bot.send_message.call_count == 1  # No wakeup message sent

    # 3) Weekend skips scan and returns should_deploy=False when news unchanged
    saturday = config.TIMEZONE.localize(datetime(2026, 12, 5, 12, 0))
    assert scan_once._run_auto_mode(bot, now=saturday) is False
    assert bot.send_message.call_count == 1


def test_scan_once_cli_wakeup_and_sleep_write_github_output_and_dedup(monkeypatch, tmp_path):
    state_path = tmp_path / "state.json"
    gh_out = tmp_path / "gh_output.txt"
    hist_path = tmp_path / "dash_hist.json"
    hist_path.write_text(json.dumps({"signals": [], "news": []}), encoding="utf-8")

    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.setattr(scan_once, "ENABLE_GOLD_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_EURUSD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "ENABLE_GBPUSD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "validate_telegram_config", lambda: ("999:TEST_TOKEN", ["111"]))
    monkeypatch.setattr(scan_once, "load_state", lambda path=None: load_state(str(state_path)))
    monkeypatch.setattr(scan_once, "save_state", lambda st, path=None: save_state(st, str(state_path)))
    monkeypatch.setattr(scan_runner, "load_state", lambda path=None: load_state(str(state_path)))
    monkeypatch.setattr(scan_runner, "save_state", lambda st, path=None: save_state(st, str(state_path)))
    monkeypatch.setattr(scan_once, "get_gold_price", lambda: {"price": 3500.0, "change_24h": 0.0, "source": "TEST"})
    monkeypatch.setattr(scan_once, "get_gold_5m", lambda limit=1500: pd.DataFrame())
    monkeypatch.setattr(scan_once, "refresh_dashboard_from_cache", lambda price=None: bool(price))
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))

    sent_messages = []

    class FakeBot:
        def __init__(self, token, chat_ids):
            self.token = token
            self.chat_ids = chat_ids

        def get_main_keyboard(self):
            return {}

        def get_scan_inline_keyboard(self):
            return {}

        def send_message(self, text, **kwargs):
            sent_messages.append(text)
            return True

    monkeypatch.setattr(scan_once, "TelegramBot", FakeBot)
    monkeypatch.setattr(scan_runner, "get_gold_4h", lambda: _make_indicator_df(210, "4h", bullish=True))
    monkeypatch.setattr(scan_runner, "get_gold_1h", lambda: _make_indicator_df(210, "1h", bullish=True))
    monkeypatch.setattr(scan_runner, "get_gold_30m", lambda: _make_indicator_df(60, "30min", bullish=True))
    monkeypatch.setattr(scan_runner, "get_gold_15m", lambda: _make_indicator_df(210, "15min", bullish=True))
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda: _make_indicator_df(60, "5min", bullish=True))
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": 3600.0, "change_24h": 0.2, "source": "TEST"})
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda df: df)
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])
    monkeypatch.setattr(scan_runner, "scan_all_engines", lambda *a, **kw: ([], "خنثی", "ok"))
    monkeypatch.setattr(scan_runner, "export_dashboard_snapshot", lambda **kw: None)
    monkeypatch.setattr(scan_once, "run_btc_sweep_scan", lambda *a, **kw: None)

    # --wakeup no longer sends any wakeup message
    monkeypatch.setattr(sys, "argv", ["scan_once.py", "--wakeup"])
    scan_once.main()
    assert len(sent_messages) == 0

    # First --sleep sends end-of-day report; second --sleep skips and sets should_deploy=false
    monkeypatch.setattr(sys, "argv", ["scan_once.py", "--sleep"])
    scan_once.main()
    assert len(sent_messages) == 1

    monkeypatch.setattr(sys, "argv", ["scan_once.py", "--sleep"])
    scan_once.main()
    assert len(sent_messages) == 1

    outputs = gh_out.read_text(encoding="utf-8").splitlines()
    assert outputs == [
        "should_deploy=true",
        "should_deploy=true",
        "should_deploy=false",
    ]


def test_config_requires_env_and_redacts_tokens(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_IDS", [])
    with pytest.raises(RuntimeError):
        config.validate_telegram_config()

    with pytest.raises(ValueError):
        TelegramBot("", ["123"])

    leaked = "400 Client Error for url: https://api.telegram.org/bot123456:ABCdef-99_xyz/sendMessage"
    masked = redact_secrets(leaked, "123456:ABCdef-99_xyz")
    assert "123456:ABCdef-99_xyz" not in masked
    assert "REDACTED_TOKEN" in masked


# ── 7. formatter.py fixes ────────────────────────────────────────────────────


def test_formatter_markdown_and_engine_count():
    msg = format_daily_summary(
        {"price": 3500.0, "change_24h": 0.5},
        [{"title": "Gold [Spot] *rally* _today_ `test`", "link": "https://example.com"}],
    )
    assert "1. [Gold (Spot) rally today test](https://example.com)" in msg
    assert "\\." not in msg

    status = format_manual_status(
        {"price": 3500.0, "change_24h": 0.0},
        pd.Series({"adx": 15.0, "rsi": 50.0}),
        "range",
    )
    assert "۴ موتور" in status
    assert "۵ موتور" not in status

    # Calendar dict formatting in daily summary
    cal_msg = format_daily_summary(
        {"price": 3500.0, "change_24h": -0.3},
        [{"title": "Core PCE", "tehran_date": "2026-11-26", "tehran_time": "17:00", "impact": "High", "forecast": "0.3%"}],
    )
    assert "Core PCE" in cal_msg
    assert "17:00" in cal_msg


# ── 8. risk_guard, lifecycle alerts, news, and backtester ────────────────────


def test_risk_guard_spread_and_high_impact_news_warning():
    now_utc = datetime(2026, 11, 26, 13, 10, tzinfo=timezone.utc)
    news = [
        {
            "title": "CPI m/m",
            "impact": "Medium",
            "date_utc": "2026-11-26T13:15:00Z",
            "tehran_time": "16:45",
        },
        {
            "title": "Core PCE Price Index",
            "impact": "High",
            "date_utc": "2026-11-26T13:30:00Z",
            "tehran_time": "17:00",
        },
    ]
    price = {"price": 3500.0, "bid": 3499.0, "ask": 3501.2, "change_24h": 0.1}
    risk = assess_market_risk(price, news, now_utc=now_utc)
    assert risk["spread"] == 2.2
    assert "اسپرد بالا" in risk["spread_warning"]
    assert "20 دقیقه تا خبر مهم USD" in risk["news_warning"]
    assert risk["nearby_high_news"]["title"] == "Core PCE Price Index"

    sig = TradingSignal(
        direction="BUY",
        entry=3500.0,
        stop_loss=3485.0,
        take_profit=3530.0,
        rr_ratio=2.0,
        win_probability=65.0,
        checks=[Check("Test", True, "ok")],
        confluence=1,
        total_checks=1,
    )
    formatted = format_signal(sig, price, risk_info=risk)
    assert "🚨 سیگنال معاملاتی جدید 🥶" in formatted
    assert "اسپرد بالا" in formatted
    assert "Core PCE Price Index" in formatted


def test_lifecycle_events_1r_tp_sl_and_no_duplicates():
    # First check: bar hits +1R (3515) without hitting TP (3530) -> emits BREAKEVEN_1R once
    idx1 = pd.DatetimeIndex(["2026-11-26 10:05:00"])
    df1 = pd.DataFrame(
        {"open": [3501.0], "high": [3518.0], "low": [3498.0], "close": [3515.0]},
        index=idx1,
    )
    signals = [
        {
            "id": "sig_life_1",
            "timestamp_utc": "2026-11-26T10:04:00Z",
            "direction": "BUY",
            "strategy_name": "اسنایپر پولبک (15M)",
            "entry": 3500.0,
            "stop_loss": 3485.0,
            "take_profit": 3530.0,
            "rr_ratio": 2.0,
            "auto_outcome": "OPEN",
        }
    ]

    evs1 = dashboard_export._evaluate_open_signals(signals, df1)
    assert len(evs1) == 1
    assert evs1[0]["type"] == "BREAKEVEN_1R"
    assert "1R" in format_lifecycle_event(evs1[0])

    # Second check on same bar -> must NOT repeat BREAKEVEN_1R
    evs2 = dashboard_export._evaluate_open_signals(signals, df1)
    assert evs2 == []

    # Third check: later bar hits TP (3530) -> emits TP_HIT once
    idx2 = pd.DatetimeIndex(["2026-11-26 10:05:00", "2026-11-26 10:10:00"])
    df2 = pd.DataFrame(
        {
            "open": [3501.0, 3515.0],
            "high": [3518.0, 3532.0],
            "low": [3498.0, 3514.0],
            "close": [3515.0, 3531.0],
        },
        index=idx2,
    )
    evs3 = dashboard_export._evaluate_open_signals(signals, df2)
    assert len(evs3) == 1
    assert evs3[0]["type"] == "TP_HIT"
    assert "تارگت خوردیم✅💲" in format_lifecycle_event(evs3[0])

    # Fourth check: already closed -> no further events
    evs4 = dashboard_export._evaluate_open_signals(signals, df2)
    assert evs4 == []


def test_fetch_news_prefers_economic_calendar(monkeypatch):
    monkeypatch.setattr(
        news_data,
        "get_economic_calendar",
        lambda: [
            {"title": "Past Event", "impact": "High", "is_past": True, "is_today": True},
            {"title": "Upcoming NFP", "impact": "High", "is_past": False, "is_today": True},
        ],
    )
    items = news_data.fetch_news(limit=3)
    assert len(items) == 1
    assert items[0]["title"] == "Upcoming NFP"
    assert items[0]["type"] == "GOLD"


def test_backtester_zero_lookahead_and_trade_simulation():
    # Verify closed HTF slice excludes unclosed 1H bar at 10:20
    idx_1h = pd.date_range("2026-11-20 08:00:00", periods=4, freq="1h")
    df_1h = pd.DataFrame({"close": [100.0, 101.0, 102.0, 103.0]}, index=idx_1h)
    sliced = _closed_slice_with_forming_tail(
        df_1h,
        t_eval=pd.Timestamp("2026-11-20 10:20:00"),
        tf_delta=pd.Timedelta(hours=1),
    )
    # 08:00 (closes 09:00) and 09:00 (closes 10:00) are closed; 10:00 (closes 11:00) is NOT!
    assert sliced.index[-2] == pd.Timestamp("2026-11-20 09:00:00")
    assert float(sliced.iloc[-2]["close"]) == 101.0

    # Synthetic 5m steady uptrend during Tehran active hours (06:30+ UTC = 10:00+ Tehran)
    df5m = _make_ohlcv_df(rows=300, start_utc="2026-11-20 07:00:00", freq="5min", base_price=3500.0, step=0.5)

    def simple_buy_strat(s4, s1, s30, s15, s5, live_price):
        if len(s5) < 40:
            return []
        return [
            TradingSignal(
                direction="BUY",
                entry=live_price,
                stop_loss=round(live_price - 5.0, 2),
                take_profit=round(live_price + 10.0, 2),
                rr_ratio=2.0,
                win_probability=65.0,
                strategy_name="Test_Uptrend",
                timeframe="5M",
                candle_ts=str(s5.index[-2]),
            )
        ]

    report = run_backtest(
        df5m=df5m,
        df15m=df5m,
        df30m=df5m,
        df1h=df5m,
        df4h=df5m,
        strategy_fn=simple_buy_strat,
        active_hours_tehran=(10, 24),
        spread_points=0.40,
        min_warmup_4h=205,
    )
    assert report.total_trades >= 1
    assert report.wins >= 1
    assert report.net_r > 0
    summary_text = format_backtest_report(report)
    assert "Test_Uptrend" in summary_text

    # Also verify built-in scan_all_engines runs cleanly in historical backtest mode
    hist_report = run_backtest(
        df5m=df5m,
        df15m=df5m,
        df30m=df5m,
        df1h=df5m,
        df4h=df5m,
        strategy_fn=None,
        active_hours_tehran=(10, 24),
        spread_points=0.40,
        min_warmup_4h=205,
    )
    assert hist_report.total_trades >= 0

    # Verify _is_candle_fresh respects simulated historical now_utc
    from strategies.multi_engine import _is_candle_fresh
    old_ts = pd.Timestamp("2025-01-10 10:00:00")
    assert _is_candle_fresh(old_ts, max_age_minutes=20, now_utc=datetime(2025, 1, 10, 10, 10, tzinfo=timezone.utc)) is True
    assert _is_candle_fresh(old_ts, max_age_minutes=20) is False


def test_sequential_signal_numbering_and_lifecycle_reference(monkeypatch, tmp_path):
    state_path = tmp_path / "state.json"
    hist_path = tmp_path / "dashboard_history.json"
    out_path = tmp_path / "dashboard_data.json"

    monkeypatch.setattr(scan_runner, "ENABLE_GOLD_SIGNALS", True)
    monkeypatch.setattr(scan_runner, "load_state", lambda: load_state(str(state_path)))
    monkeypatch.setattr(scan_runner, "save_state", lambda st: save_state(st, str(state_path)))
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "_fetch_economic_news", lambda existing=None: [])
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])

    df4h = _make_indicator_df(210, "4h", bullish=True)
    df1h = _make_indicator_df(210, "1h", bullish=True)
    df30 = _make_indicator_df(60, "30min", bullish=True)
    df15 = _make_indicator_df(210, "15min", bullish=True)
    df5 = _make_indicator_df(60, "5min", bullish=True)

    monkeypatch.setattr(scan_runner, "get_gold_4h", lambda: df4h)
    monkeypatch.setattr(scan_runner, "get_gold_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_gold_30m", lambda: df30)
    monkeypatch.setattr(scan_runner, "get_gold_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda: df5)
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": 3600.0, "change_24h": 0.3, "source": "TEST"})
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda df: df)

    def _make_sig(strat: str, ts: str):
        return TradingSignal(
            direction="BUY",
            entry=3600.0,
            stop_loss=3585.0,
            take_profit=3630.0,
            rr_ratio=2.0,
            win_probability=62.0,
            checks=[Check("Trend", True, "ok")],
            confluence=1,
            total_checks=1,
            timeframe="4H + 1H + 15M",
            strategy_name=strat,
            candle_ts=ts,
        )

    sent_texts = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.get_scan_inline_keyboard.return_value = {}

    def _capture_send(text, **kwargs):
        sent_texts.append(text)
        return True

    bot.send_message.side_effect = _capture_send

    # Signal #1
    monkeypatch.setattr(
        scan_runner,
        "scan_all_engines",
        lambda *a, **kw: ([_make_sig("اسنایپر پولبک (15M)", "2026-11-26 11:45:00")], "صعودی", "ok"),
    )
    scan_runner.run_gold_scan(bot, is_manual=False)
    assert "XAU/USD | سیگنال #1" in sent_texts[0]
    assert load_state(str(state_path))["last_signal_num"] == 1

    # Failed send must NOT burn #2
    bot.send_message.side_effect = lambda text, **kwargs: False
    monkeypatch.setattr(
        scan_runner,
        "scan_all_engines",
        lambda *a, **kw: ([_make_sig("اسنایپر پولبک (15M)", "2026-11-26 12:00:00")], "صعودی", "ok"),
    )
    scan_runner.run_gold_scan(bot, is_manual=True)
    assert load_state(str(state_path))["last_signal_num"] == 1

    # Signal #2 succeeds (manual so bypasses 120m cooldown cleanly)
    bot.send_message.side_effect = _capture_send
    scan_runner.run_gold_scan(bot, is_manual=True)
    assert "سیگنال #2" in sent_texts[1]
    assert load_state(str(state_path))["last_signal_num"] == 2

    exported = json.loads(out_path.read_text(encoding="utf-8"))
    nums = [s["signal_num"] for s in exported["signals"]]
    assert nums == [2, 1]

    # Lifecycle alerts reference exact signal number
    msg_1r = format_lifecycle_event({"type": "BREAKEVEN_1R", "signal": exported["signals"][1]})
    msg_tp = format_lifecycle_event({"type": "TP_HIT", "signal": exported["signals"][0]})
    msg_sl = format_lifecycle_event({"type": "SL_HIT", "signal": exported["signals"][0]})
    assert "سیگنال #1" in msg_1r
    assert "سیگنال #2" in msg_tp
    assert "سیگنال #2" in msg_sl

    # Legacy pre-numbering signal falls back to timestamp instead of #None
    legacy_msg = format_lifecycle_event({
        "type": "BREAKEVEN_1R",
        "signal": {
            "direction": "SELL",
            "strategy_name": "اسکالپ دقیق (5M)",
            "timestamp_tehran": "2026-11-26 13:00",
            "entry": 3560.44,
            "stop_loss": 3566.0,
            "take_profit": 3550.44,
            "rr_ratio": 1.8,
        },
    })
    assert "None" not in legacy_msg
    assert "2026-11-26 13:00" in legacy_msg


def test_gold_signals_disabled_by_default_flag(monkeypatch, tmp_path):
    assert config.ENABLE_GOLD_SIGNALS is False

    state_path = tmp_path / "state.json"
    hist_path = tmp_path / "dashboard_history.json"
    out_path = tmp_path / "dashboard_data.json"

    monkeypatch.setattr(scan_runner, "load_state", lambda: load_state(str(state_path)))
    monkeypatch.setattr(scan_runner, "save_state", lambda st: save_state(st, str(state_path)))
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "_fetch_economic_news", lambda existing=None: [])
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])

    df4h = _make_indicator_df(210, "4h", bullish=True)
    df1h = _make_indicator_df(210, "1h", bullish=True)
    df30 = _make_indicator_df(60, "30min", bullish=True)
    df15 = _make_indicator_df(210, "15min", bullish=True)
    df5 = _make_indicator_df(60, "5min", bullish=True)

    monkeypatch.setattr(scan_runner, "get_gold_4h", lambda: df4h)
    monkeypatch.setattr(scan_runner, "get_gold_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_gold_30m", lambda: df30)
    monkeypatch.setattr(scan_runner, "get_gold_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda: df5)
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": 3600.0, "change_24h": 0.3, "source": "TEST"})
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda df: df)

    called = {"engines": False}

    def _fail_if_called(*a, **kw):
        called["engines"] = True
        return ([], "صعودی", "ok")

    monkeypatch.setattr(scan_runner, "scan_all_engines", _fail_if_called)

    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.get_scan_inline_keyboard.return_value = {}

    scan_runner.run_gold_scan(bot, is_manual=False)
    assert called["engines"] is False
    bot.send_message.assert_not_called()

    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert exported["signals"] == []
    assert "غیرفعال" in exported["market"]["reason_1h"]


def _make_eurusd_indicator_df(rows: int = 215, freq: str = "1h", bullish: bool = True, start_utc: str = "2026-11-10 00:00:00") -> pd.DataFrame:
    idx = pd.date_range(start_utc, periods=rows, freq=freq)
    df = pd.DataFrame(index=idx)
    if bullish:
        df["open"] = 1.09200
        df["close"] = 1.09250
        df["high"] = 1.09280
        df["low"] = 1.09180
        df["ema_20"] = 1.09220
        df["ema_50"] = 1.09100
        df["ema_200"] = 1.08900
        df["vwap"] = 1.09190
        df["rsi"] = 52.0
        df["rsi_7"] = 48.0
        df["macd"] = 0.0003
        df["macd_signal"] = 0.0002
        df["macd_hist"] = 0.0001
        df["bb_upper"] = 1.09350
        df["bb_middle"] = 1.09200
        df["bb_lower"] = 1.09050
        df["bb_pct"] = 0.65
        df["atr"] = 0.00050
        df["adx"] = 24.0
        df["adx_pos"] = 28.0
        df["adx_neg"] = 14.0
        df["stoch_k"] = 0.40
        df["stoch_d"] = 0.35
        df["osc_k"] = 45.0
        df["osc_d"] = 40.0
    else:
        df["open"] = 1.08800
        df["close"] = 1.08750
        df["high"] = 1.08820
        df["low"] = 1.08720
        df["ema_20"] = 1.08780
        df["ema_50"] = 1.08900
        df["ema_200"] = 1.09100
        df["vwap"] = 1.08810
        df["rsi"] = 48.0
        df["rsi_7"] = 52.0
        df["macd"] = -0.0003
        df["macd_signal"] = -0.0002
        df["macd_hist"] = -0.0001
        df["bb_upper"] = 1.08950
        df["bb_middle"] = 1.08800
        df["bb_lower"] = 1.08650
        df["bb_pct"] = 0.35
        df["atr"] = 0.00050
        df["adx"] = 24.0
        df["adx_pos"] = 14.0
        df["adx_neg"] = 28.0
        df["stoch_k"] = 0.60
        df["stoch_d"] = 0.65
        df["osc_k"] = 55.0
        df["osc_d"] = 60.0
    return df


def test_eurusd_risk_guard_blocks_high_spread_and_eur_news():
    now_utc = datetime(2026, 11, 26, 13, 10, tzinfo=timezone.utc)
    eur_news = [
        {
            "title": "ECB Monetary Policy Statement",
            "country": "EUR",
            "impact": "High",
            "date_utc": "2026-11-26T13:25:00Z",
            "tehran_time": "16:55",
        }
    ]
    tight_price = {"price": 1.09250, "bid": 1.09248, "ask": 1.09252, "change_24h": 0.2}
    r_news = assess_market_risk(
        tight_price,
        eur_news,
        now_utc=now_utc,
        news_window_before_min=30,
        news_window_after_min=30,
        max_spread_alert=1.2,
        pip_size=0.0001,
        spread_digits=1,
        currencies=("USD", "EUR"),
        block_on_warning=True,
    )
    assert r_news["blocked"] is True
    assert r_news["spread"] == 0.4
    assert r_news["spread_unit"] == "pips"
    assert "EUR" in r_news["news_warning"]

    wide_price = {"price": 1.09250, "bid": 1.09240, "ask": 1.09258, "change_24h": 0.2}
    r_spread = assess_market_risk(
        wide_price,
        [],
        now_utc=now_utc,
        max_spread_alert=1.2,
        pip_size=0.0001,
        spread_digits=1,
        currencies=("USD", "EUR"),
        block_on_warning=True,
    )
    assert r_spread["blocked"] is True
    assert r_spread["spread"] == 1.8
    assert "pips" in r_spread["spread_warning"]


def test_eurusd_engines_breakout_pullback_and_runner(monkeypatch, tmp_path):
    from strategies.eurusd_engine import (
        _check_session_breakout,
        can_send_eurusd_signal,
        record_eurusd_signal,
        scan_eurusd_engines,
    )

    # Build a synthetic weekday 15m/5m session on 2026-11-26 (Thursday)
    df1h = _make_eurusd_indicator_df(220, "1h", bullish=True, start_utc="2026-11-15 00:00:00")

    # 30m bars covering prior day + Asian session 00:00..06:30 (range 1.09000..1.09200 = 20 pips) + 07:00 breakout
    idx30 = pd.date_range("2026-11-25 14:00:00", periods=37, freq="30min")  # up to 08:00? -> 37*30m = 18.5h -> 07:30 forming, 07:00 closed
    df30 = pd.DataFrame(index=idx30)
    df30["open"] = 1.09100
    df30["high"] = 1.09200
    df30["low"] = 1.09000
    df30["close"] = 1.09120
    df30["vwap"] = 1.09150
    df30["atr"] = 0.00060
    df30["adx"] = 23.0
    # 07:00 closed bar (iloc[-2]) breaks above 1.09200 + 1 pip = 1.09210
    df30.iloc[-2, df30.columns.get_loc("open")] = 1.09180
    df30.iloc[-2, df30.columns.get_loc("close")] = 1.09230
    df30.iloc[-2, df30.columns.get_loc("high")] = 1.09240

    # M5 df with H1 aligned pullback setup at iloc[-2] (2026-11-26 07:25 UTC)
    df5 = _make_eurusd_indicator_df(220, "5min", bullish=True, start_utc="2026-11-25 13:15:00")
    df5.iloc[-3, df5.columns.get_loc("osc_k")] = 38.0
    df5.iloc[-3, df5.columns.get_loc("osc_d")] = 42.0
    df5.iloc[-2, df5.columns.get_loc("low")] = 1.09210  # <= ema_20 (1.09220) + 1.5 pips
    df5.iloc[-2, df5.columns.get_loc("open")] = 1.09215
    df5.iloc[-2, df5.columns.get_loc("close")] = 1.09245  # > open & > vwap (1.09190)
    df5.iloc[-2, df5.columns.get_loc("osc_k")] = 46.0
    df5.iloc[-2, df5.columns.get_loc("osc_d")] = 41.0

    df15 = _make_eurusd_indicator_df(60, "15min", bullish=True, start_utc="2026-11-25 12:00:00")
    now_eval = datetime(2026, 11, 26, 7, 32, tzinfo=timezone.utc)

    cands, htf_text, _ = scan_eurusd_engines(df1h, df30, df15, df5, live_price=1.09240, now_utc=now_eval)
    names = [c.strategy_name for c in cands]
    # Stage-2: Asian breakout retired from live scan (failed IS gate in baseline);
    # it remains available via _check_session_breakout for research reproducibility.
    assert "شکست رنج آسیا (30M)" not in names
    assert "پولبک روند + VWAP (5M)" not in names
    assert "صعودی" in htf_text

    sig30 = _check_session_breakout(
        df30, df1h, 1.09240, 30, "30M", "شکست رنج آسیا (30M)", 8.0, False, 55.0,
        now_utc=now_eval, bid_price=1.09239, ask_price=1.09243,
    )
    assert sig30 is not None
    assert sig30.symbol == "EUR/USD"
    assert sig30.decimals == 5
    assert round((sig30.entry - sig30.stop_loss) / 0.0001, 1) >= 8.0

    # Formatter shows 5 decimals, pips, and no '$' on EUR/USD prices
    msg = format_signal(sig30, {"price": 1.09240, "change_24h": 0.25, "source": "OANDA:EURUSD"}, risk_info={"spread": 0.3, "spread_unit": "pips"})
    assert "1.09240" in msg
    assert "pips" in msg
    assert "$1.09" not in msg

    # Session dedup + 30m cooldown
    st = load_state(str(tmp_path / "eurusd_state.json"))
    assert can_send_eurusd_signal(sig30, st, now_utc=now_eval)[0] is True
    record_eurusd_signal(sig30, st, now_utc=now_eval)
    assert can_send_eurusd_signal(sig30, st, now_utc=now_eval + timedelta(minutes=5))[0] is False

    # End-to-end run_eurusd_scan exports 5-decimal JSON & blocks when spread > 1.2 pips
    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"
    monkeypatch.setattr(scan_runner, "get_eurusd_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_eurusd_30m", lambda: df30)
    monkeypatch.setattr(scan_runner, "get_eurusd_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "get_eurusd_5m", lambda: df5)
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda d: d)
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "_fetch_economic_news", lambda existing=None: [])
    monkeypatch.setattr(scan_runner, "save_state", lambda s, path=None: save_state(s, str(tmp_path / "eurusd_state2.json")))

    # Wide spread (> 2.5 pips) -> blocked!
    monkeypatch.setattr(scan_runner, "get_eurusd_price", lambda: {"price": 1.09240, "bid": 1.09220, "ask": 1.09250, "change_24h": 0.2, "source": "TEST"})
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.get_scan_inline_keyboard.return_value = {}
    scan_runner.run_eurusd_scan(bot, is_manual=False, state=load_state(str(tmp_path / "eurusd_state2.json")))
    bot.send_message.assert_not_called()
    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert exported["market"]["symbol"] == "EUR/USD"
    assert exported["market"]["decimals"] == 5
    assert "مسدود" in exported["market"]["reason_1h"]


def test_evaluate_signals_symbol_isolation_and_be_outcome():
    idx = pd.DatetimeIndex(["2026-12-01 10:05:00", "2026-12-01 10:10:00"])
    df5_fx = pd.DataFrame(
        {
            "open": [1.09200, 1.09310],
            "high": [1.09320, 1.09320],  # +1R (1.09300) reached on bar 1!
            "low": [1.09190, 1.09180],   # then pulls back below entry (1.09200) on bar 2 -> BE_HIT!
            "close": [1.09310, 1.09190],
        },
        index=idx,
    )
    signals = [
        {
            "id": "gold_open",
            "symbol": "XAU/USD",
            "timestamp_utc": "2026-12-01T10:00:00Z",
            "direction": "BUY",
            "entry": 3500.0,
            "stop_loss": 3485.0,
            "take_profit": 3530.0,
            "auto_outcome": "OPEN",
        },
        {
            "id": "fx_be",
            "symbol": "EUR/USD",
            "timestamp_utc": "2026-12-01T10:00:00Z",
            "direction": "BUY",
            "entry": 1.09200,
            "stop_loss": 1.09100,
            "take_profit": 1.09350,
            "rr_ratio": 1.5,
            "auto_outcome": "OPEN",
        },
    ]
    evs = dashboard_export._evaluate_open_signals(signals, df5_fx, active_symbol="EUR/USD")
    # Gold signal must NOT be touched by EUR/USD candles
    assert signals[0]["auto_outcome"] == "OPEN"
    # EUR/USD signal hit +1R then returned to entry -> be_outcome is BE_HIT
    assert signals[1]["be_outcome"] == "BE_HIT"
    assert any(e["type"] == "BREAKEVEN_1R" for e in evs)


def test_weekly_report_lot_pnl_and_friday_auto_dedup(monkeypatch, tmp_path):
    from strategies.weekly_report import compute_weekly_stats

    now_fri = datetime(2026, 12, 4, 19, 0, tzinfo=timezone.utc)  # Friday 22:30 Tehran
    signals = [
        {
            "id": "w1",
            "symbol": "EUR/USD",
            "signal_num": 1,
            "timestamp_utc": "2026-11-30T08:00:00Z",  # Mon
            "direction": "BUY",
            "entry": 1.09000,
            "stop_loss": 1.08900,   # 10 pips risk
            "take_profit": 1.09150, # 15 pips reward
            "rr_ratio": 1.5,
            "auto_outcome": "TP_HIT",
            "be_outcome": "TP_HIT",
        },
        {
            "id": "w2",
            "symbol": "EUR/USD",
            "signal_num": 2,
            "timestamp_utc": "2026-12-01T09:00:00Z",  # Tue
            "direction": "SELL",
            "entry": 1.09200,
            "stop_loss": 1.09300,   # 10 pips risk
            "take_profit": 1.09050,
            "rr_ratio": 1.5,
            "auto_outcome": "SL_HIT",
            "be_outcome": "SL_HIT",
        },
        {
            "id": "w3",
            "symbol": "EUR/USD",
            "signal_num": 3,
            "timestamp_utc": "2026-12-02T10:00:00Z",  # Wed
            "direction": "BUY",
            "entry": 1.09100,
            "stop_loss": 1.09000,
            "take_profit": 1.09250,
            "rr_ratio": 1.5,
            "auto_outcome": "SL_HIT",
            "be_outcome": "BE_HIT",  # saved at 1R!
        },
        {
            "id": "old_prev_week",
            "symbol": "EUR/USD",
            "signal_num": 0,
            "timestamp_utc": "2026-11-27T10:00:00Z",  # prior week -> excluded
            "direction": "BUY",
            "entry": 1.08000,
            "stop_loss": 1.07900,
            "take_profit": 1.08200,
            "rr_ratio": 2.0,
            "auto_outcome": "TP_HIT",
            "be_outcome": "TP_HIT",
        },
    ]
    stats = compute_weekly_stats(signals, symbol="EUR/USD", now_utc=now_fri)
    assert stats["total"] == 3
    assert stats["tp_count"] == 1
    assert stats["sl_count"] == 1
    assert stats["be_count"] == 1
    assert stats["net_pips"] == 5.0  # +15 - 10 + 0
    lots = {r["lot"]: r for r in stats["lot_breakdown"]}
    assert lots[0.01] == {"lot": 0.01, "profit_usd": 1.5, "loss_usd": 1.0, "net_usd": 0.5}
    assert lots[0.03] == {"lot": 0.03, "profit_usd": 4.5, "loss_usd": 3.0, "net_usd": 1.5}
    assert lots[0.05] == {"lot": 0.05, "profit_usd": 7.5, "loss_usd": 5.0, "net_usd": 2.5}

    from bot.formatter import format_weekly_report
    msg = format_weekly_report(stats)
    assert "0.01" in msg and "0.03" in msg and "0.05" in msg
    assert "+$0.50" in msg and "+$1.50" in msg and "+$2.50" in msg
    assert "وضعیت نامعلوم: 1" in msg

    # Verify Friday 22:35 Tehran stays active (no early 10:30 PM sleep), and
    # Friday midnight / Sat 00:05 Tehran auto-mode sends sleep + weekly report once (deduped)
    state_path = tmp_path / "state_eurusd.json"
    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"
    hist_path.write_text(json.dumps({"signals": signals, "news": []}), encoding="utf-8")

    monkeypatch.setattr(scan_once, "ENABLE_EURUSD_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_GBPUSD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "ENABLE_GOLD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "load_state", lambda path=None: load_state(str(state_path)))
    monkeypatch.setattr(scan_once, "save_state", lambda st, path=None: save_state(st, str(state_path)))
    monkeypatch.setattr(scan_once, "get_eurusd_price", lambda: {"price": 1.09150, "change_24h": 0.1, "source": "TEST"})
    monkeypatch.setattr(scan_once, "get_eurusd_5m", lambda limit=1500: pd.DataFrame())
    monkeypatch.setattr(scan_once, "refresh_dashboard_from_cache", lambda price=None: True)
    monkeypatch.setattr(scan_once, "run_eurusd_scan", lambda *a, **kw: None)
    monkeypatch.setattr(scan_once, "run_btc_sweep_scan", lambda *a, **kw: None)
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)

    sent = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.send_message.side_effect = lambda text, **kw: sent.append(text) or True

    fri_2235 = config.TIMEZONE.localize(datetime(2026, 12, 4, 22, 35))
    scan_once._run_auto_mode(bot, now=fri_2235)
    assert len(sent) == 0  # Still active until 00:00 AM!

    sat_0005 = config.TIMEZONE.localize(datetime(2026, 12, 5, 0, 5))
    scan_once._run_auto_mode(bot, now=sat_0005)
    assert len(sent) == 2  # sleep + weekly report

    scan_once._run_auto_mode(bot, now=sat_0005 + timedelta(minutes=5))
    assert len(sent) == 2  # no duplicates!


def test_mfe_mae_tracking_in_sl_and_tp_messages():
    # Signal goes +12.0 pips in profit before reversing to SL (-10.0 pips)
    idx = pd.DatetimeIndex(["2026-12-01 10:05:00", "2026-12-01 10:10:00"])
    df5 = pd.DataFrame(
        {
            "open": [1.09200, 1.09310],
            "high": [1.09320, 1.09315],  # +12.0 pips peak!
            "low": [1.09180, 1.09090],   # hits SL (1.09100) on bar 2
            "close": [1.09310, 1.09095],
        },
        index=idx,
    )
    sigs = [
        {
            "id": "mfe_sl_1",
            "symbol": "EUR/USD",
            "decimals": 5,
            "signal_num": 7,
            "timestamp_utc": "2026-12-01T10:00:00Z",
            "direction": "BUY",
            "strategy_name": "پولبک روند + VWAP (5M)",
            "entry": 1.09200,
            "stop_loss": 1.09100,
            "take_profit": 1.09350,
            "rr_ratio": 1.5,
            "auto_outcome": "OPEN",
        }
    ]
    evs = dashboard_export._evaluate_open_signals(sigs, df5, active_symbol="EUR/USD")
    assert sigs[0]["auto_outcome"] == "SL_HIT"
    assert sigs[0]["max_profit_pips"] == 12.0
    assert sigs[0]["max_profit_r"] == 1.2
    sl_ev = next(e for e in evs if e["type"] == "SL_HIT")
    sl_msg = format_lifecycle_event(sl_ev)
    assert sl_msg == "📊 سیگنال #7 | EUR/USD\nاستاپ خورد❌"

    # Winning trade that dipped -4.0 pips before hitting TP (+15.0 pips)
    df5_tp = pd.DataFrame(
        {
            "open": [1.09200, 1.09170],
            "high": [1.09210, 1.09360],
            "low": [1.09160, 1.09170],   # -4.0 pips MAE before TP
            "close": [1.09170, 1.09355],
        },
        index=idx,
    )
    sigs_tp = [
        {
            "id": "mfe_tp_1",
            "symbol": "EUR/USD",
            "decimals": 5,
            "signal_num": 8,
            "timestamp_utc": "2026-12-01T10:00:00Z",
            "direction": "BUY",
            "strategy_name": "پولبک روند + VWAP (5M)",
            "entry": 1.09200,
            "stop_loss": 1.09100,
            "take_profit": 1.09350,
            "rr_ratio": 1.5,
            "auto_outcome": "OPEN",
        }
    ]
    evs_tp = dashboard_export._evaluate_open_signals(sigs_tp, df5_tp, active_symbol="EUR/USD")
    assert sigs_tp[0]["auto_outcome"] == "TP_HIT"
    assert sigs_tp[0]["max_dd_pips"] == 4.0
    tp_msg = format_lifecycle_event(evs_tp[0])
    assert tp_msg == "📊 سیگنال #8 | EUR/USD\nتارگت خوردیم✅💲"


def test_be_outcome_preserved_when_5m_window_rolls_forward():
    sigs = [
        {
            "signal_num": 1,
            "symbol": "EUR/USD",
            "signal": "BUY",
            "entry": 1.09200,
            "sl": 1.09100,
            "tp": 1.09350,
            "timestamp_utc": "2026-12-01 08:00:00",
            "auto_outcome": "SL_HIT",
            "be_outcome": "BE_HIT",
            "alerted_1r": True,
            "alerted_close": True,
        }
    ]
    # Later 5m bars completely outside the original signal window (entry window fell off df5m)
    later_idx = pd.DatetimeIndex(["2026-12-03 10:00:00", "2026-12-03 10:05:00"])
    df5_later = pd.DataFrame(
        {
            "open": [1.09000, 1.08950],
            "high": [1.09020, 1.08980],
            "low": [1.08940, 1.08900],
            "close": [1.08960, 1.08920],
            "volume": [100.0, 100.0],
        },
        index=later_idx,
    )
    events = dashboard_export._evaluate_open_signals(sigs, df5_later, active_symbol="EUR/USD")
    assert events == []
    assert sigs[0]["auto_outcome"] == "SL_HIT"
    assert sigs[0]["be_outcome"] == "BE_HIT"


def test_manual_scan_same_bar_sends_preview_without_duplicating_number(tmp_path, monkeypatch):
    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"
    state_path = tmp_path / "eurusd_state.json"

    df1h = _make_ohlcv_df(rows=80, start_utc="2026-11-28 00:00:00", freq="1h", base_price=1.08500, step=0.0001)
    df30 = _make_ohlcv_df(rows=60, start_utc="2026-11-30 00:00:00", freq="30min", base_price=1.09000, step=0.0001)
    df15 = _make_ohlcv_df(rows=60, start_utc="2026-11-30 12:00:00", freq="15min", base_price=1.09100, step=0.0001)
    df5 = _make_ohlcv_df(rows=60, start_utc="2026-12-01 06:00:00", freq="5min", base_price=1.09200, step=0.00005)
    candle_ts = str(df30.index[-1])

    sig = TradingSignal(
        direction="BUY",
        entry=1.09240,
        stop_loss=1.09140,
        take_profit=1.09390,
        rr_ratio=1.5,
        win_probability=62.0,
        checks=[Check("تست", True, "ok")],
        timeframe="30M",
        strategy_name="شکست رنج آسیا (30M)",
        candle_ts=candle_ts,
        symbol="EUR/USD",
        decimals=5,
    )

    monkeypatch.setattr(scan_runner, "get_eurusd_price", lambda: {"price": 1.09240, "bid": 1.09238, "ask": 1.09242, "change_24h": 0.1, "source": "TEST"})
    monkeypatch.setattr(scan_runner, "get_eurusd_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_eurusd_30m", lambda: df30)
    monkeypatch.setattr(scan_runner, "get_eurusd_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "get_eurusd_5m", lambda: df5)
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda d: d)
    monkeypatch.setattr(scan_runner, "get_eurusd_htf_bias", lambda d: ("BUY", "صعودی (BULLISH)"))
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])
    monkeypatch.setattr(scan_runner, "scan_eurusd_engines", lambda *args, **kwargs: ([sig], "صعودی (BULLISH)", "ok"))
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "_fetch_economic_news", lambda existing=None: [])
    monkeypatch.setattr(scan_runner, "save_state", lambda s, path=None: save_state(s, str(state_path)))

    state = load_state(str(state_path))
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.get_scan_inline_keyboard.return_value = {}
    bot.send_message.return_value = True

    # 1) Auto scan emits Signal #1
    scan_runner.run_eurusd_scan(bot, is_manual=False, state=state)
    assert state["last_signal_num"] == 1
    assert state["last_engine_bar"][sig.strategy_name] == candle_ts
    assert "EUR/USD | سیگنال #1" in bot.send_message.call_args_list[-1][0][0]

    # 2) Immediate --manual scan on the SAME candle_ts sends preview, does NOT bump to #2
    scan_runner.run_eurusd_scan(bot, is_manual=True, state=state)
    assert state["last_signal_num"] == 1
    assert state["last_engine_bar"][sig.strategy_name] == candle_ts
    manual_msg = bot.send_message.call_args_list[-1][0][0]
    assert "پیش‌نمایش اسکن دستی" in manual_msg


def test_new_minimal_message_templates_and_daily_sleep_report():
    from bot.formatter import format_sleep_message
    from strategies.weekly_report import compute_daily_stats

    sat_0005 = config.TIMEZONE.localize(datetime(2026, 12, 3, 0, 5))
    signals = [
        {
            "id": "d1",
            "symbol": "EUR/USD",
            "signal_num": 1,
            "timestamp_utc": "2026-12-02T09:00:00Z",  # 12:30 Tehran Dec 2
            "direction": "BUY",
            "entry": 1.08000,
            "stop_loss": 1.07900,
            "take_profit": 1.08150,
            "rr_ratio": 1.5,
            "auto_outcome": "TP_HIT",
            "be_outcome": "TP_HIT",
        },
        {
            "id": "d2",
            "symbol": "EUR/USD",
            "signal_num": 2,
            "timestamp_utc": "2026-12-02T14:00:00Z",  # 17:30 Tehran Dec 2
            "direction": "SELL",
            "entry": 1.08300,
            "stop_loss": 1.08400,
            "take_profit": 1.08150,
            "rr_ratio": 1.5,
            "auto_outcome": "SL_HIT",
            "be_outcome": "SL_HIT",
        },
        {
            "id": "d3",
            "symbol": "EUR/USD",
            "signal_num": 3,
            "timestamp_utc": "2026-12-02T19:30:00Z",  # 23:00 Tehran Dec 2
            "direction": "SELL",
            "entry": 1.08400,
            "stop_loss": 1.08500,
            "take_profit": 1.08250,
            "rr_ratio": 1.5,
            "auto_outcome": "OPEN",
            "be_outcome": "OPEN",
        },
        {
            "id": "prev_day",
            "symbol": "EUR/USD",
            "signal_num": 0,
            "timestamp_utc": "2026-12-01T12:00:00Z",  # Dec 1 -> excluded
            "direction": "BUY",
            "entry": 1.08000,
            "stop_loss": 1.07900,
            "take_profit": 1.08150,
            "rr_ratio": 1.5,
            "auto_outcome": "TP_HIT",
            "be_outcome": "TP_HIT",
        },
    ]

    daily = compute_daily_stats(signals, symbol="EUR/USD", now=sat_0005)
    assert daily["session_date"] == "2026-12-02"
    assert daily["date_label"] == "02 Dec 2026"
    assert daily["total"] == 3
    assert daily["tp_count"] == 1
    assert daily["sl_count"] == 1
    assert daily["unknown_count"] == 1

    eod_msg = format_sleep_message(
        {"price": 1.08387, "change_24h": -0.17},
        symbol="EUR/USD",
        decimals=5,
        stats=daily,
    )
    assert "🌙 گزارش پایان روز معاملاتی" in eod_msg
    assert "EUR/USD | 02 Dec 2026" in eod_msg
    assert "کل معاملات: 3" in eod_msg
    assert "🎯 معاملات موفق: 1" in eod_msg
    assert "🛑 معاملات ناموفق: 1" in eod_msg
    assert "⏳ وضعیت نامعلوم: 1" in eod_msg
    assert "📈 نرخ موفقیت: 50%" in eod_msg
    assert "0.01 +$0.50" in eod_msg
    assert "💹 آخرین قیمت: 1.08387" in eod_msg

    # Empty day message
    empty_msg = format_sleep_message(
        {"price": 1.08387},
        symbol="EUR/USD",
        decimals=5,
        stats={"total": 0, "date_label": "02 Dec 2026"},
    )
    assert "EUR/USD | 02 Dec 2026" in empty_msg
    assert "امروز معامله‌ای ثبت نشد." in empty_msg

    # Breakeven 1R message
    be_msg = format_lifecycle_event({
        "type": "BREAKEVEN_1R",
        "signal": {
            "symbol": "EUR/USD",
            "decimals": 5,
            "signal_num": 5,
            "direction": "SELL",
            "entry": 1.08240,
            "take_profit": 1.08150,
        },
    })
    assert "🛡️ هشدار ریسک‌فری | +1R" in be_msg
    assert "📊 سیگنال #5 | EUR/USD" in be_msg
    assert "📉 موقعیت: SELL" in be_msg
    assert "استاپ لاس را به نقطه ورود منتقل کنید (Break Even)." in be_msg


def test_pre_1r_pullback_does_not_falsely_trigger_be_on_replay():
    # Bar 1 dips against SELL (+2.5 pips above entry), Bar 2 hits +1R, Bar 3 hits TP directly
    idx2 = pd.DatetimeIndex(["2026-12-02 14:45:00", "2026-12-02 15:30:00"])
    df_1r = pd.DataFrame(
        {
            "open": [1.08580, 1.08540],
            "high": [1.08604, 1.08541],
            "low": [1.08560, 1.08493],
            "close": [1.08570, 1.08500],
        },
        index=idx2,
    )
    sigs = [
        {
            "id": "sig_3_replay",
            "symbol": "EUR/USD",
            "decimals": 5,
            "signal_num": 3,
            "timestamp_utc": "2026-12-02T14:45:00Z",
            "direction": "SELL",
            "entry": 1.08579,
            "stop_loss": 1.08656,
            "take_profit": 1.08464,
            "rr_ratio": 1.5,
            "auto_outcome": "OPEN",
        }
    ]
    evs1 = dashboard_export._evaluate_open_signals(sigs, df_1r, active_symbol="EUR/USD")
    assert [e["type"] for e in evs1] == ["BREAKEVEN_1R"]
    assert sigs[0]["alerted_1r"] is True
    assert sigs[0]["be_outcome"] == "OPEN"

    # Subsequent scan before TP must NOT falsely mark be_outcome=BE_HIT from Bar 1 pullback
    idx3 = pd.DatetimeIndex(["2026-12-02 14:45:00", "2026-12-02 15:30:00", "2026-12-02 16:05:00"])
    df_tp = pd.DataFrame(
        {
            "open": [1.08580, 1.08540, 1.08495],
            "high": [1.08604, 1.08541, 1.08497],
            "low": [1.08560, 1.08493, 1.08454],
            "close": [1.08570, 1.08500, 1.08460],
        },
        index=idx3,
    )
    evs2 = dashboard_export._evaluate_open_signals(sigs, df_tp, active_symbol="EUR/USD")
    assert [e["type"] for e in evs2] == ["TP_HIT"]
    assert sigs[0]["auto_outcome"] == "TP_HIT"
    assert sigs[0]["be_outcome"] == "TP_HIT"

    # Already-corrupted closed signal self-heals when 5m window still covers entry, with 0 duplicate events
    corrupted = [
        {
            "id": "sig_3_corrupted",
            "symbol": "EUR/USD",
            "decimals": 5,
            "signal_num": 3,
            "timestamp_utc": "2026-12-02T14:45:00Z",
            "direction": "SELL",
            "entry": 1.08579,
            "stop_loss": 1.08656,
            "take_profit": 1.08464,
            "rr_ratio": 1.5,
            "auto_outcome": "TP_HIT",
            "be_outcome": "BE_HIT",
            "alerted_1r": True,
        }
    ]
    evs3 = dashboard_export._evaluate_open_signals(corrupted, df_tp, active_symbol="EUR/USD")
    assert evs3 == []
    assert corrupted[0]["be_outcome"] == "TP_HIT"
    assert corrupted[0]["be_verified_v2"] is True


def test_mongo_store_migration_override_and_secret_redaction(monkeypatch, tmp_path):
    from data import mongo_store
    from strategies import multi_engine

    leaked = "pymongo error for mongodb+srv://aradvafaee2_db_user:SuperSecret123@trading-bot.penaq0w.mongodb.net/"
    masked = redact_secrets(leaked, "")
    assert "SuperSecret123" not in masked
    assert "aradvafaee2_db_user" not in masked

    state_file = tmp_path / "state_eurusd.json"
    state_file.write_text(
        json.dumps({"last_signal_num": 6, "last_sleep_date": "2026-12-02"}),
        encoding="utf-8",
    )
    hist_file = tmp_path / "dashboard_history.json"
    hist_file.write_text(
        json.dumps({
            "signals": [{"id": "sig_6", "signal_num": 6, "symbol": "EUR/USD", "timestamp_utc": "2026-12-03T08:55:00Z"}],
            "news": [{"title": "NFP"}],
            "market": {"price": 1.08351},
        }),
        encoding="utf-8",
    )

    fake_state_store = {}
    fake_hist_store = {}

    monkeypatch.setattr(multi_engine, "is_mongo_enabled", lambda: True)
    monkeypatch.setattr(multi_engine, "mongo_load_state", lambda k: fake_state_store.get(k))
    monkeypatch.setattr(
        multi_engine,
        "mongo_save_state",
        lambda k, st: fake_state_store.__setitem__(k, dict(st)) or True,
    )

    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_file))
    monkeypatch.setattr(dashboard_export, "is_mongo_enabled", lambda: True)
    monkeypatch.setattr(
        dashboard_export,
        "mongo_load_history",
        lambda: dict(fake_hist_store["data"]) if "data" in fake_hist_store else None,
    )
    monkeypatch.setattr(
        dashboard_export,
        "mongo_save_history",
        lambda h: fake_hist_store.__setitem__("data", dict(h)) or True,
    )

    # 1) First run auto-migrates local JSON cache -> MongoDB
    loaded_st = multi_engine.load_state(str(state_file))
    assert loaded_st["last_signal_num"] == 6
    assert fake_state_store["state_eurusd.json"]["last_signal_num"] == 6

    loaded_hist = dashboard_export._load_history()
    assert len(loaded_hist["signals"]) == 1
    assert loaded_hist["signals"][0]["signal_num"] == 6
    assert fake_hist_store["data"]["signals"][0]["id"] == "sig_6"

    # 2) MongoDB overrides stale local cache on subsequent runs
    fake_state_store["state_eurusd.json"]["last_signal_num"] = 9
    assert multi_engine.load_state(str(state_file))["last_signal_num"] == 9

    fake_hist_store["data"]["signals"].append({"id": "sig_7", "signal_num": 7, "symbol": "EUR/USD"})
    assert len(dashboard_export._load_history()["signals"]) == 2

    # 3) Save updates MongoDB
    multi_engine.save_state({**loaded_st, "last_signal_num": 10}, str(state_file))
    assert fake_state_store["state_eurusd.json"]["last_signal_num"] == 10

    # Ensure mongo_store module imports cleanly even when URI is empty
    monkeypatch.delenv("MONGODB_URI", raising=False)
    assert mongo_store.is_mongo_enabled() is False


def test_legacy_last_sleep_date_does_not_block_and_weekly_cron_dedup(monkeypatch, tmp_path):
    state_path = tmp_path / "state_eurusd.json"
    hist_path = tmp_path / "dash_hist.json"
    state_path.write_text(json.dumps({"last_sleep_date": "2026-12-03"}), encoding="utf-8")
    hist_path.write_text(json.dumps({"signals": [], "news": []}), encoding="utf-8")

    monkeypatch.setattr(scan_once, "ENABLE_EURUSD_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_GBPUSD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "ENABLE_GOLD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "validate_telegram_config", lambda: ("999:TEST_TOKEN", ["111"]))
    monkeypatch.setattr(scan_once, "load_state", lambda path=None: load_state(str(state_path)))
    monkeypatch.setattr(scan_once, "save_state", lambda st, path=None: save_state(st, str(state_path)))
    monkeypatch.setattr(scan_once, "get_eurusd_price", lambda: {"price": 1.08300, "change_24h": 0.0, "source": "TEST"})
    monkeypatch.setattr(scan_once, "get_eurusd_5m", lambda limit=1500: pd.DataFrame())
    monkeypatch.setattr(scan_once, "refresh_dashboard_from_cache", lambda price=None: True)
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))

    sent = []

    class FakeBot:
        def __init__(self, token, chat_ids):
            pass

        def get_main_keyboard(self):
            return {}

        def send_message(self, text, **kwargs):
            sent.append(text)
            return True

    monkeypatch.setattr(scan_once, "TelegramBot", FakeBot)

    # Legacy last_sleep_date="2026-12-03" must NOT block Dec 3 EOD report at Dec 4 00:05
    dec4_0005 = config.TIMEZONE.localize(datetime(2026, 12, 4, 0, 5))
    bot = FakeBot("t", ["1"])
    sent_flag, _ = scan_once.send_sleep_if_needed(bot, load_state(str(state_path)), now=dec4_0005)
    assert sent_flag is True
    assert load_state(str(state_path))["last_sleep_session"] == "2026-12-03"

    # Second call for same session skips
    sent_flag2, _ = scan_once.send_sleep_if_needed(bot, load_state(str(state_path)), now=dec4_0005 + timedelta(minutes=5))
    assert sent_flag2 is False

    # Weekly report: scheduled --weekly-report (no --force) must NOT duplicate after first send
    monkeypatch.setattr(sys, "argv", ["scan_once.py", "--weekly-report"])
    scan_once.main()
    count_after_first = len(sent)
    scan_once.main()
    assert len(sent) == count_after_first

    # Explicit --weekly-report --force DOES resend when manually requested
    monkeypatch.setattr(sys, "argv", ["scan_once.py", "--weekly-report", "--force"])
    scan_once.main()
    assert len(sent) == count_after_first + 1


def test_trendo_ecn_bid_ask_breakout_window_and_freshness():
    from data import eurusd as eurusd_data
    from strategies.eurusd_engine import _check_session_breakout, scan_eurusd_engines

    assert eurusd_data.EURUSD_TV_SYMBOLS[:2] == ("PEPPERSTONE:EURUSD", "ICMARKETS:EURUSD")
    assert config.EURUSD_MAX_SPREAD_PIPS == 1.5
    assert config.EURUSD_COMMISSION_PIPS == 0.6

    df1h = _make_eurusd_indicator_df(220, "1h", bullish=True, start_utc="2026-11-15 00:00:00")
    df15 = _make_eurusd_indicator_df(60, "15min", bullish=True, start_utc="2026-11-25 12:00:00")

    # 30m Asian breakout at 07:00 UTC executes BUY on Ask price (bid/ask spread modeled)
    idx30 = pd.date_range("2026-11-25 14:00:00", periods=37, freq="30min")
    df30 = pd.DataFrame(index=idx30)
    df30["open"] = 1.09100
    df30["high"] = 1.09200
    df30["low"] = 1.09000
    df30["close"] = 1.09120
    df30["vwap"] = 1.09150
    df30["atr"] = 0.00060
    df30["adx"] = 23.0
    df30.iloc[-2, df30.columns.get_loc("open")] = 1.09180
    df30.iloc[-2, df30.columns.get_loc("close")] = 1.09230
    df30.iloc[-2, df30.columns.get_loc("high")] = 1.09240

    # Stale 5m bar (15m older than 11m max_age from bar open) must NOT emit a delayed 5M signal
    df5_stale = _make_eurusd_indicator_df(220, "5min", bullish=True, start_utc="2026-11-25 13:05:00")
    df5_stale.iloc[-3, df5_stale.columns.get_loc("osc_k")] = 38.0
    df5_stale.iloc[-3, df5_stale.columns.get_loc("osc_d")] = 42.0
    df5_stale.iloc[-2, df5_stale.columns.get_loc("low")] = 1.09210
    df5_stale.iloc[-2, df5_stale.columns.get_loc("open")] = 1.09215
    df5_stale.iloc[-2, df5_stale.columns.get_loc("close")] = 1.09245
    df5_stale.iloc[-2, df5_stale.columns.get_loc("osc_k")] = 46.0
    df5_stale.iloc[-2, df5_stale.columns.get_loc("osc_d")] = 41.0

    now_eval = datetime(2026, 11, 26, 7, 32, tzinfo=timezone.utc)
    cands, _, _ = scan_eurusd_engines(
        df1h, df30, df15, df5_stale,
        live_price=1.09240,
        now_utc=now_eval,
        bid_price=1.09239,
        ask_price=1.09243,
    )
    names = [c.strategy_name for c in cands]
    assert "شکست رنج آسیا (30M)" not in names  # retired from live scan in Stage-2
    assert "پولبک روند + VWAP (5M)" not in names
    sig30 = _check_session_breakout(
        df30, df1h, 1.09240, 30, "30M", "شکست رنج آسیا (30M)", 8.0, False, 55.0,
        now_utc=now_eval, bid_price=1.09239, ask_price=1.09243,
    )
    assert sig30 is not None
    assert sig30.entry == 1.09243  # BUY filled on Ask

    # Late afternoon Asian breakout (14:00 UTC) must be ignored by 07-11 UTC cutoff
    idx30_late = pd.date_range("2026-11-25 21:00:00", periods=37, freq="30min")
    df30_late = df30.copy()
    df30_late.index = idx30_late
    df1h_late = _make_eurusd_indicator_df(220, "1h", bullish=True, start_utc="2026-11-15 07:00:00")
    assert (
        _check_session_breakout(
            df30_late, df1h_late, 1.09240, 30, "30M", "شکست رنج آسیا (30M)", 8.0, False, 55.0,
            now_utc=datetime(2026, 11, 26, 15, 2, tzinfo=timezone.utc),
        )
        is None
    )


def test_trendo_portfolio_guard_backtester_and_commission():
    from strategies.backtester import _simulate_trade_exit
    from strategies.eurusd_engine import assess_eurusd_portfolio_guard
    from strategies.weekly_report import compute_weekly_stats

    now_utc = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    open_and_losing = [
        {
            "symbol": "EUR/USD",
            "timestamp_utc": "2026-12-03T08:00:00Z",
            "direction": "SELL",
            "entry": 1.08500,
            "stop_loss": 1.08600,
            "take_profit": 1.08350,
            "rr_ratio": 1.5,
            "commission_pips": 0.6,
            "auto_outcome": "SL_HIT",
        },
        {
            "symbol": "EUR/USD",
            "timestamp_utc": "2026-12-03T09:00:00Z",
            "direction": "SELL",
            "entry": 1.08400,
            "stop_loss": 1.08500,
            "take_profit": 1.08250,
            "rr_ratio": 1.5,
            "commission_pips": 0.6,
            "auto_outcome": "SL_HIT",
        },
        {
            "symbol": "EUR/USD",
            "timestamp_utc": "2026-12-03T11:30:00Z",
            "direction": "SELL",
            "entry": 1.08200,
            "stop_loss": 1.08260,
            "take_profit": 1.08110,
            "rr_ratio": 1.5,
            "commission_pips": 0.6,
            "auto_outcome": "OPEN",
        },
    ]
    guard = assess_eurusd_portfolio_guard(open_and_losing, now_utc=now_utc)
    assert "SELL" in guard["blocked_directions"]
    assert "BUY" not in guard["blocked_directions"]
    assert guard["daily_loss_blocked"] is True
    assert guard["daily_net_r"] < -2.0

    # Weekly stats with explicit Trendo $6/lot (0.6 pip) commission
    w_stats = compute_weekly_stats(
        open_and_losing[:2],
        symbol="EUR/USD",
        now_utc=now_utc,
        commission_pips=0.6,
    )
    lots = {r["lot"]: r for r in w_stats["lot_breakdown"]}
    assert lots[0.01]["commission_usd"] == 0.12  # 2 trades * $0.06
    assert lots[0.01]["net_usd"] == -2.12

    # Full-spread Bid/Ask replay: SELL hits SL when bar high + spread >= SL
    sig_sell = TradingSignal(
        direction="SELL",
        entry=1.09000,
        stop_loss=1.09100,
        take_profit=1.08850,
        rr_ratio=1.5,
        win_probability=58.0,
        symbol="EUR/USD",
        decimals=5,
    )
    fut = pd.DataFrame(
        {"open": [1.09020], "high": [1.09095], "low": [1.08980], "close": [1.09040]},
        index=pd.DatetimeIndex(["2026-12-03 10:05:00"]),
    )
    # Bid high is 1.09095 (< 1.09100), but Ask high with 1.0 pip spread is 1.09105 >= 1.09100 -> SL!
    ex_px, _, out = _simulate_trade_exit(sig_sell, fut, spread_points=0.00010, commission_points=0.00006)
    assert out == "SL"
    assert ex_px == 1.09100


def _make_gbpusd_squeeze_1h_df(direction: str = "BUY") -> pd.DataFrame:
    """Build synthetic 1H GBP/USD OHLCV ending on a compressed breakout bar (iloc[-2])."""
    n = 225
    # End forming bar at Thu 2026-12-03 11:00 UTC -> closed bar iloc[-2] at 10:00 UTC (t_eval=11:00 UTC)
    idx = pd.date_range(end="2026-12-03 11:00:00", periods=n, freq="1h")
    rows = []
    base = 1.26000 if direction == "BUY" else 1.28000
    for i in range(n):
        if i < n - 30:
            # First establish higher/lower slope for EMA50 vs EMA200 with normal range
            drift = (i * 0.00015) if direction == "BUY" else (-i * 0.00015)
            c = base + drift
            o = c - (0.0004 if direction == "BUY" else -0.0004)
            h = max(o, c) + 0.0022
            l = min(o, c) - 0.0022
        elif i < n - 2:
            # 28-bar tight compression zone (narrow BB width < q25 & inside KC)
            anchor = rows[-1][3]
            step = (0.00001 if i % 2 == 0 else -0.00001)
            c = anchor + step
            o = c - step
            h = max(o, c) + 0.00025
            l = min(o, c) - 0.00025
        elif i == n - 2:
            # Closed breakout bar iloc[-2]
            anchor = rows[-1][3]
            if direction == "BUY":
                o = anchor
                c = anchor + 0.0020
                h = c + 0.0002
                l = o - 0.0001
            else:
                o = anchor
                c = anchor - 0.0020
                h = o + 0.0001
                l = c - 0.0002
        else:
            # Forming bar iloc[-1]
            c = rows[-1][3]
            o = c
            h = c + 0.0001
            l = c - 0.0001
        rows.append((o, h, l, c, 100.0))

    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=idx)


def test_gbpusd_squeeze_engine_buy_sell_and_sl_cap():
    from strategies.gbpusd_engine import scan_gbpusd_squeeze_engine

    df_buy = _make_gbpusd_squeeze_1h_df("BUY")
    now_buy = (df_buy.index[-2] + pd.Timedelta(hours=1, minutes=5)).to_pydatetime().replace(tzinfo=timezone.utc)
    close_buy = float(df_buy.iloc[-2]["close"])
    sigs_buy, _, reason_buy = scan_gbpusd_squeeze_engine(
        df_buy,
        live_price=close_buy,
        now_utc=now_buy,
        bid_price=close_buy - 0.00002,
        ask_price=close_buy + 0.00002,
    )
    assert len(sigs_buy) == 1, f"Expected BUY signal, got none ({reason_buy})"
    sb = sigs_buy[0]
    assert sb.symbol == "GBP/USD"
    assert sb.timeframe == "1H Squeeze"
    assert sb.strategy_name == config.GBPUSD_STRATEGY_NAME
    assert sb.direction == "BUY"
    assert sb.entry == pytest.approx(close_buy + 0.00002, abs=1e-6)
    assert sb.rr_ratio == 1.6
    sl_pips_b = (sb.entry - sb.stop_loss) / config.GBPUSD_PIP
    assert 10.0 - 1e-6 <= sl_pips_b <= 25.0 + 1e-6

    df_sell = _make_gbpusd_squeeze_1h_df("SELL")
    now_sell = (df_sell.index[-2] + pd.Timedelta(hours=1, minutes=5)).to_pydatetime().replace(tzinfo=timezone.utc)
    close_sell = float(df_sell.iloc[-2]["close"])
    sigs_sell, _, reason_sell = scan_gbpusd_squeeze_engine(
        df_sell,
        live_price=close_sell,
        now_utc=now_sell,
        bid_price=close_sell - 0.00002,
        ask_price=close_sell + 0.00002,
    )
    assert len(sigs_sell) == 1, f"Expected SELL signal, got none ({reason_sell})"
    ss = sigs_sell[0]
    assert ss.direction == "SELL"
    assert ss.entry == pytest.approx(close_sell - 0.00002, abs=1e-6)
    sl_pips_s = (ss.stop_loss - ss.entry) / config.GBPUSD_PIP
    assert 10.0 - 1e-6 <= sl_pips_s <= 25.0 + 1e-6


def test_gbpusd_formatter_header_and_lifecycle():
    from bot.formatter import format_lifecycle_event, format_signal

    sig = TradingSignal(
        direction="BUY",
        entry=1.29000,
        stop_loss=1.28850,
        take_profit=1.29240,
        rr_ratio=1.6,
        win_probability=52.0,
        strategy_name=config.GBPUSD_STRATEGY_NAME,
        timeframe="2H",
        symbol="GBP/USD",
        decimals=5,
        signal_num=1,
    )
    msg = format_signal(sig, {"price": 1.29000})
    assert msg.startswith("سیگنال جدید(استراتژی زن خیانتکار)")
    assert "GBP/USD" in msg

    tp_ev = {"type": "TP_HIT", "signal": {"symbol": "GBP/USD", "signal_num": 1, "direction": "BUY",
                                          "strategy_name": config.GBPUSD_STRATEGY_NAME}}
    ev_msg = format_lifecycle_event(tp_ev)
    assert "GBP/USD (استراتژی زن خیانتکار)" in ev_msg
    assert "تارگت خوردیم" in ev_msg


def test_gbpusd_isolation_history_reports_and_scan_runner(monkeypatch, tmp_path):
    from bot.formatter import format_sleep_message, format_weekly_report
    from strategies.weekly_report import generate_live_daily_stats, generate_live_weekly_stats

    gbp_state_path = tmp_path / "state_gbpusd.json"
    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"

    eur_existing_sig = {
        "id": "eur_keep_1",
        "symbol": "EUR/USD",
        "signal_num": 5,
        "timestamp_utc": "2026-12-03T10:00:00Z",
        "direction": "BUY",
        "entry": 1.09000,
        "stop_loss": 1.08900,
        "take_profit": 1.09150,
        "rr_ratio": 1.5,
        "auto_outcome": "TP_HIT",
        "be_outcome": "TP_HIT",
    }
    eur_market = {"symbol": "EUR/USD", "price": 1.09123, "decimals": 5}
    hist_path.write_text(
        json.dumps({"signals": [eur_existing_sig], "market": eur_market, "news": []}),
        encoding="utf-8",
    )

    df1h = _make_gbpusd_squeeze_1h_df("BUY")
    close_px = float(df1h.iloc[-2]["close"])
    now_utc = (df1h.index[-2] + pd.Timedelta(hours=1, minutes=5)).to_pydatetime().replace(tzinfo=timezone.utc)

    monkeypatch.setattr(scan_runner, "ENABLE_GBPUSD_SIGNALS", True)
    monkeypatch.setattr(scan_runner, "GBPUSD_STATE_FILE", str(gbp_state_path))
    monkeypatch.setattr(scan_runner, "get_gbpusd_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_gbpusd_5m", lambda limit=1500: pd.DataFrame())

    # Stage-2 GBP engine (15M day pullback): craft a BUY setup on df15 whose
    # closed bar (iloc[-2] = 2026-12-03 10:45 UTC) dips to the BB zone with an
    # Stochastic cross while price sits in the upper part of the day range.
    df15 = _make_eurusd_indicator_df(300, "15min", bullish=True, start_utc="2026-11-30 08:15:00")
    _off = close_px - 1.09250
    for _col in ("open", "close", "high", "low", "ema_20", "ema_50", "ema_200", "vwap",
                 "bb_upper", "bb_middle", "bb_lower"):
        df15[_col] = df15[_col] + _off
    df15.iloc[-3, df15.columns.get_loc("osc_k")] = 38.0
    df15.iloc[-3, df15.columns.get_loc("osc_d")] = 42.0
    df15.iloc[-2, df15.columns.get_loc("osc_k")] = 46.0
    _bb_mid = float(df15.iloc[-2]["bb_middle"])
    df15.iloc[-2, df15.columns.get_loc("low")] = _bb_mid - 0.0010
    monkeypatch.setattr(scan_runner, "get_gbpusd_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda d: d)
    monkeypatch.setattr(
        scan_runner,
        "get_gbpusd_price",
        lambda: {"price": close_px, "bid": close_px - 0.00002, "ask": close_px + 0.00002, "spread_pips": 0.4},
    )
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)

    sent_msgs = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.get_scan_inline_keyboard.return_value = {}
    bot.send_message.side_effect = lambda text, **kw: sent_msgs.append(text) or True

    scan_runner.run_gbpusd_scan(bot, is_manual=False, now=now_utc)
    assert len(sent_msgs) == 1
    assert sent_msgs[0].startswith("🚨 سیگنال معاملاتی جدید")  # Stage-2 engine, not زن خیانتکار

    saved_hist = json.loads(hist_path.read_text(encoding="utf-8"))
    # Primary EUR/USD signals and market remain completely untouched
    assert len(saved_hist["signals"]) == 1
    assert saved_hist["signals"][0]["id"] == "eur_keep_1"
    assert saved_hist["market"]["symbol"] == "EUR/USD"
    # GBP/USD recorded separately in gbpusd_signals & gbpusd_market
    assert len(saved_hist["gbpusd_signals"]) == 1
    assert saved_hist["gbpusd_signals"][0]["symbol"] == "GBP/USD"
    assert saved_hist["gbpusd_market"]["symbol"] == "GBP/USD"

    # Dedicated daily & weekly stats remain separated
    saved_hist["gbpusd_signals"][0]["auto_outcome"] = "TP_HIT"
    saved_hist["gbpusd_signals"][0]["be_outcome"] = "TP_HIT"
    saved_hist["gbpusd_signals"][0]["timestamp_utc"] = "2026-12-03T12:00:00Z"
    hist_path.write_text(json.dumps(saved_hist), encoding="utf-8")

    dec4_0005 = config.TIMEZONE.localize(datetime(2026, 12, 4, 0, 5))
    eur_daily = generate_live_daily_stats(symbol="EUR/USD", now=dec4_0005)
    gbp_daily = generate_live_daily_stats(symbol="GBP/USD", now=dec4_0005)
    assert eur_daily["total"] == 1
    assert gbp_daily["total"] == 1

    sleep_txt = format_sleep_message(
        {"price": 1.09123},
        symbol="EUR/USD",
        decimals=5,
        stats=eur_daily,
        extra_sections=[(f"{config.GBPUSD_STRATEGY_NAME} (GBP/USD)", gbp_daily)],
    )
    assert "EUR/USD" in sleep_txt
    assert f"🧩 بخش مجزا: {config.GBPUSD_STRATEGY_NAME} (GBP/USD)" in sleep_txt

    fri_utc = datetime(2026, 12, 4, 19, 0, tzinfo=timezone.utc)
    eur_weekly = generate_live_weekly_stats(symbol="EUR/USD", now_utc=fri_utc)
    gbp_weekly = generate_live_weekly_stats(symbol="GBP/USD", now_utc=fri_utc)
    weekly_txt = format_weekly_report(
        eur_weekly,
        extra_sections=[(f"{config.GBPUSD_STRATEGY_NAME} (GBP/USD)", gbp_weekly)],
    )
    assert f"🧩 بخش مجزا: {config.GBPUSD_STRATEGY_NAME} (GBP/USD)" in weekly_txt


def test_dashboard_export_merges_us30_and_btcusd_from_indices_db(monkeypatch, tmp_path):
    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"
    hist_path.write_text(
        json.dumps({"signals": [], "gbpusd_signals": [], "market": {"symbol": "EUR/USD", "price": 1.085}, "news": []}),
        encoding="utf-8",
    )

    indices_payload = {
        "us30_signals": [
            {
                "id": "us30_1",
                "symbol": "US30",
                "decimals": 1,
                "signal_num": 1,
                "direction": "SELL",
                "entry": 50800.0,
                "stop_loss": 50970.0,
                "take_profit": 50562.0,
                "rr_ratio": 1.4,
                "auto_outcome": "TP_HIT",
            }
        ],
        "btcusd_signals": [
            {
                "id": "btc_1",
                "symbol": "BTCUSD",
                "decimals": 2,
                "signal_num": 2,
                "direction": "BUY",
                "entry": 46500.0,
                "stop_loss": 46100.0,
                "take_profit": 47060.0,
                "rr_ratio": 1.4,
                "auto_outcome": "TP_HIT",
            }
        ],
        "us30_market": {"symbol": "US30", "decimals": 1, "price": 50762.9, "htf_bias": "BEARISH"},
        "btcusd_market": {"symbol": "BTCUSD", "decimals": 2, "price": 46920.0, "htf_bias": "BULLISH"},
    }

    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "is_mongo_enabled", lambda: True)
    monkeypatch.setattr(dashboard_export, "mongo_load_history", lambda: json.loads(hist_path.read_text(encoding="utf-8")))
    monkeypatch.setattr(dashboard_export, "mongo_save_history", lambda h: True)
    monkeypatch.setattr(dashboard_export, "mongo_load_indices_snapshot", lambda symbols=("US30", "BTCUSD"), max_signals=80: indices_payload)
    monkeypatch.setattr(dashboard_export, "_fetch_economic_news", lambda existing=None: [])

    changed = dashboard_export.refresh_dashboard_from_cache()
    assert changed is True

    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(written["us30_signals"]) == 1
    assert written["us30_market"]["price"] == 50762.9
    assert len(written["btcusd_signals"]) == 1
    assert written["btcusd_market"]["price"] == 46920.0
    assert written["market"]["symbol"] == "EUR/USD"


def test_retired_eurusd_5m_records_purged_while_keeping_30m_and_us30(monkeypatch, tmp_path):
    from data import mongo_store

    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"
    hist_path.write_text(
        json.dumps(
            {
                "signals": [
                    {"id": "eur_5m", "symbol": "EUR/USD", "timeframe": "H1 + 5M", "strategy_name": "پولبک روند + VWAP (5M)"},
                    {"id": "eur_30m", "symbol": "EUR/USD", "timeframe": "H1 + 30M", "strategy_name": "شکست رنج آسیا (30M)"},
                ],
                "gbpusd_signals": [],
                "us30_signals": [
                    {"id": "us30_5m", "symbol": "US30", "timeframe": "H1 + 5M", "strategy_name": "پولبک روند + VWAP (5M)"}
                ],
                "market": {"symbol": "EUR/USD", "price": 1.085},
                "news": [],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "is_mongo_enabled", lambda: False)
    monkeypatch.setattr(dashboard_export, "_fetch_economic_news", lambda existing=None: [])

    dashboard_export.refresh_dashboard_from_cache()
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert [s["id"] for s in written["signals"]] == ["eur_30m"]
    assert [s["id"] for s in written["us30_signals"]] == ["us30_5m"]
    assert dashboard_export.is_retired_eurusd_5m_signal({"symbol": "US30", "timeframe": "H1 + 5M", "strategy_name": "VWAP (5M)"}) is False

    fake_signals_col = MagicMock()
    fake_signals_col.delete_many.return_value = MagicMock(deleted_count=10)
    fake_meta_col = MagicMock()
    fake_meta_col.find_one.return_value = None
    fake_db = {"signals": fake_signals_col, "dashboard_meta": fake_meta_col}
    mongo_store._purge_retired_eurusd_5m(fake_db)
    fake_signals_col.delete_many.assert_called_once()
    fake_meta_col.update_one.assert_called_once()

    fake_gbp_col = MagicMock()
    fake_gbp_col.delete_many.return_value = MagicMock(deleted_count=1)
    fake_signals_col.reset_mock()
    fake_meta_col.reset_mock()
    mongo_store._purge_pre_launch_signals(
        {"signals": fake_signals_col, "gbpusd_signals": fake_gbp_col, "dashboard_meta": fake_meta_col}
    )
    fake_signals_col.delete_many.assert_called_once_with({"timestamp_utc": {"$lt": mongo_store.LAUNCH_CUTOFF_UTC}})
    fake_gbp_col.delete_many.assert_called_once_with({"timestamp_utc": {"$lt": mongo_store.LAUNCH_CUTOFF_UTC}})


def test_delayed_morning_cron_never_sends_sleep_and_clears_false_stamp(monkeypatch):
    from data import mongo_store

    fake_state_col = MagicMock()
    fake_state_col.update_many.return_value = MagicMock(modified_count=1)
    fake_meta_col = MagicMock()
    fake_meta_col.find_one.return_value = None
    mongo_store._clear_false_sleep_20261208({"bot_state": fake_state_col, "dashboard_meta": fake_meta_col})
    fake_state_col.update_many.assert_called_once_with(
        {"data.last_sleep_session": "2026-12-08"},
        {"$set": {"data.last_sleep_session": "", "data.last_sleep_date": ""}},
    )
    fake_meta_col.update_one.assert_called_once()

    bot = MagicMock(spec=TelegramBot)
    bot.send_message.return_value = True
    bot.get_main_keyboard.return_value = {}

    called = {"sleep": 0, "scan": 0}
    monkeypatch.setattr(scan_once, "ENABLE_EURUSD_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_GBPUSD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "ENABLE_GOLD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "load_state", lambda p=None: {})
    monkeypatch.setattr(scan_once, "send_sleep_if_needed", lambda *a, **kw: (called.__setitem__("sleep", called["sleep"] + 1) or True, True))
    monkeypatch.setattr(scan_once, "run_eurusd_scan", lambda *a, **kw: called.__setitem__("scan", called["scan"] + 1))
    monkeypatch.setattr(scan_once, "run_btc_sweep_scan", lambda *a, **kw: None)

    # 10:19 AM Tehran (delayed morning cron via --auto) must run scan, NOT sleep report
    tue_1019 = config.TIMEZONE.localize(datetime(2026, 12, 8, 10, 19))
    scan_once._run_auto_mode(bot, now=tue_1019)
    assert called["sleep"] == 0 and called["scan"] == 1

    # 00:35 AM Tehran (within 00:00-00:40 EOD window) triggers sleep check cleanly
    wed_0035 = config.TIMEZONE.localize(datetime(2026, 12, 9, 0, 35))
    scan_once._run_auto_mode(bot, now=wed_0035)
    assert called["sleep"] == 1


def test_gbpusd_period_stats_tp_sl_pnl_in_pips_and_r():
    # Regression: GBP/USD must use FX pip math (0.0001, $10/pip/lot) like EUR/USD.
    # Entry 1.2700, SL 20p below, TP 32p above (RR 1.6), commission 0.6p.
    from strategies.weekly_report import _compute_period_stats

    base = {
        "symbol": "GBP/USD",
        "timestamp_utc": "2026-12-08T10:00:00Z",
        "entry": 1.2700,
        "stop_loss": 1.2680,
        "take_profit": 1.2732,
        "rr_ratio": 1.6,
        "commission_pips": 0.6,
    }
    start = datetime(2026, 12, 8, tzinfo=timezone.utc)
    end = datetime(2026, 12, 9, tzinfo=timezone.utc)

    tp = _compute_period_stats(
        [dict(base, auto_outcome="TP_HIT", be_outcome="TP_HIT")], start, end, symbol="GBP/USD"
    )
    assert tp["net_pips"] == pytest.approx(31.4)
    assert tp["net_r"] == pytest.approx(1.57)
    assert tp["lot_breakdown"][0]["net_usd"] == pytest.approx(3.14)

    sl = _compute_period_stats(
        [dict(base, auto_outcome="SL_HIT", be_outcome="SL_HIT")], start, end, symbol="GBP/USD"
    )
    assert sl["net_pips"] == pytest.approx(-20.6)
    assert sl["net_r"] == pytest.approx(-1.03)
    assert sl["lot_breakdown"][0]["net_usd"] == pytest.approx(-2.06)


def test_economic_calendar_includes_gbp_events(monkeypatch):
    # Regression: GBP high-impact news must reach the GBP risk guard.
    from data import dashboard_export as dm

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return [
                {"country": "GBP", "impact": "High", "title": "UK CPI", "date": "2026-12-09T07:00:00Z",
                 "forecast": "3.0%", "previous": "3.0%", "actual": ""},
                {"country": "USD", "impact": "High", "title": "US CPI", "date": "2026-12-09T13:30:00Z",
                 "forecast": "2.0%", "previous": "2.0%", "actual": ""},
                {"country": "JPY", "impact": "High", "title": "BoJ", "date": "2026-12-09T03:00:00Z",
                 "forecast": "", "previous": "", "actual": ""},
            ]

    monkeypatch.setattr(dm.requests, "get", lambda *a, **k: _Resp())
    out = dm._fetch_economic_news([])
    assert [(e["country"], e["title"]) for e in out] == [("GBP", "UK CPI"), ("USD", "US CPI")]


def test_risk_guard_fail_closed_without_valid_bid_ask():
    # Regression: blocking mode must block when Bid/Ask is missing/invalid,
    # instead of silently allowing entry with an unverifiable spread.
    from strategies.risk_guard import assess_market_risk

    missing = assess_market_risk(
        {"price": 1.27}, [], block_on_warning=True, pip_size=0.0001, max_spread_alert=1.8
    )
    assert missing["blocked"] is True
    assert "Bid/Ask" in missing["block_reason"]

    crossed = assess_market_risk(
        {"bid": 1.2702, "ask": 1.2700}, [], block_on_warning=True, pip_size=0.0001, max_spread_alert=1.8
    )
    assert crossed["blocked"] is True

    # Advisory mode (e.g. Gold) stays non-blocking as before.
    advisory = assess_market_risk({"price": 4000.0}, [], block_on_warning=False)
    assert advisory["blocked"] is False


def test_fx_price_enriches_missing_bid_ask_from_swissquote(monkeypatch):
    # TV quote without Bid/Ask must borrow spread from Swissquote fallback
    # instead of fabricating bid=ask=price (which hid real spread).
    from data import eurusd as eur_mod

    monkeypatch.setattr(
        eur_mod, "_get_eurusd_tv_ws_quote",
        lambda: {"price": 1.085, "change_24h": 0.1, "source": "PEPPERSTONE:EURUSD"},
    )
    monkeypatch.setattr(
        eur_mod, "_get_eurusd_swissquote_quote",
        lambda: {"price": 1.085, "bid": 1.08501, "ask": 1.08503, "spread_pips": 0.2,
                 "source": "Swissquote EUR/USD"},
    )
    out = eur_mod.get_eurusd_price()
    assert out["bid"] == 1.08501 and out["ask"] == 1.08503
    assert out["spread_pips"] == pytest.approx(0.2)


def test_report_lots_and_news_windows_match_team_setup():
    # Team trades fixed lots 0.01/0.03/0.05; agreed news blackout is +-15m.
    from strategies.weekly_report import DEFAULT_LOTS

    assert DEFAULT_LOTS == (0.01, 0.03, 0.05)
    assert config.EURUSD_NEWS_BEFORE_MIN == 15
    assert config.EURUSD_NEWS_AFTER_MIN == 15
    assert config.GBPUSD_NEWS_BEFORE_MIN == 15
    assert config.GBPUSD_NEWS_AFTER_MIN == 15


def test_eurusd_pullback_xcf_requires_gbp_confirmation():
    from strategies.eurusd_engine import _check_eurusd_pullback_xcf, scan_eurusd_engines

    df1h = _make_eurusd_indicator_df(220, "1h", bullish=True, start_utc="2026-11-15 00:00:00")
    df30 = _make_eurusd_indicator_df(260, "30min", bullish=True, start_utc="2026-11-20 00:00:00")
    df30.iloc[-3, df30.columns.get_loc("osc_k")] = 38.0
    df30.iloc[-3, df30.columns.get_loc("osc_d")] = 42.0
    df30.iloc[-3, df30.columns.get_loc("rsi_7")] = 35.0
    df30.iloc[-2, df30.columns.get_loc("osc_k")] = 46.0
    df30.iloc[-2, df30.columns.get_loc("low")] = float(df30.iloc[-2]["ema_20"]) + 0.00010
    now_eval = (df30.index[-2] + pd.Timedelta(minutes=35)).to_pydatetime().replace(tzinfo=timezone.utc)
    close_px = float(df30.iloc[-2]["close"])

    gbp_bull = _make_gbpusd_squeeze_1h_df("BUY")
    gbp_bear = _make_gbpusd_squeeze_1h_df("SELL")

    sig = _check_eurusd_pullback_xcf(
        df30, df1h, gbp_bull, live_price=close_px, now_utc=now_eval,
        bid_price=close_px - 0.00002, ask_price=close_px + 0.00002,
    )
    assert sig is not None and sig.direction == "BUY"
    assert sig.strategy_name == "پولبک روند (30M) + تأیید پوند"
    assert sig.rr_ratio == 1.5

    assert _check_eurusd_pullback_xcf(
        df30, df1h, gbp_bear, live_price=close_px, now_utc=now_eval,
        bid_price=close_px - 0.00002, ask_price=close_px + 0.00002,
    ) is None
    assert _check_eurusd_pullback_xcf(df30, df1h, None, live_price=close_px, now_utc=now_eval) is None

    cands, _, _ = scan_eurusd_engines(
        df1h, df30, df30, df30, live_price=close_px, now_utc=now_eval,
        bid_price=close_px - 0.00002, ask_price=close_px + 0.00002, gbp_df1h=gbp_bull,
    )
    assert [c.strategy_name for c in cands] == ["پولبک روند (30M) + تأیید پوند"]


def test_gbp15_day_pullback_engine_and_day_filter():
    from strategies.gbpusd_engine import _check_gbp15_day_pullback

    df1h = _make_gbpusd_squeeze_1h_df("BUY")
    close_px = float(df1h.iloc[-2]["close"])
    df15 = _make_eurusd_indicator_df(300, "15min", bullish=True, start_utc="2026-11-30 08:15:00")
    _off = close_px - 1.09250
    for _col in ("open", "close", "high", "low", "ema_20", "ema_50", "ema_200", "vwap",
                 "bb_upper", "bb_middle", "bb_lower"):
        df15[_col] = df15[_col] + _off
    df15.iloc[-3, df15.columns.get_loc("osc_k")] = 38.0
    df15.iloc[-3, df15.columns.get_loc("osc_d")] = 42.0
    df15.iloc[-2, df15.columns.get_loc("osc_k")] = 46.0
    df15.iloc[-2, df15.columns.get_loc("low")] = float(df15.iloc[-2]["bb_middle"]) - 0.0010
    now_eval = (df15.index[-2] + pd.Timedelta(minutes=20)).to_pydatetime().replace(tzinfo=timezone.utc)

    sig = _check_gbp15_day_pullback(
        df15, df1h, live_price=close_px, now_utc=now_eval,
        bid_price=close_px - 0.00002, ask_price=close_px + 0.00002,
    )
    assert sig is not None and sig.direction == "BUY"
    assert sig.strategy_name == "پولبک روزانه پوند (15M)"
    assert sig.rr_ratio == 1.5
    assert 8.0 - 1e-6 <= (sig.entry - sig.stop_loss) / config.GBPUSD_PIP <= 30.0 + 1e-6

    # Day-range filter: an earlier same-day spike high pushes BUY position <60% -> no signal
    df15_spiked = df15.copy()
    df15_spiked.iloc[-10, df15_spiked.columns.get_loc("high")] += 0.0100
    assert _check_gbp15_day_pullback(
        df15_spiked, df1h, live_price=close_px, now_utc=now_eval,
        bid_price=close_px - 0.00002, ask_price=close_px + 0.00002,
    ) is None











def test_ai_snapshot_excludes_forming_bar_and_client_parses(monkeypatch):
    from strategies import ai_price_action as ai

    df30 = _make_eurusd_indicator_df(120, "30min", bullish=True, start_utc="2026-11-20 00:00:00")
    df1h = _make_eurusd_indicator_df(120, "1h", bullish=True, start_utc="2026-11-15 00:00:00")
    snap = ai.build_snapshot(
        "EURUSD", df30, df1h,
        {"price": 1.0925, "bid": 1.09248, "ask": 1.09252},
        [{"title": "CPI", "country": "USD", "in_minutes": 40}],
        now_utc=datetime(2026, 11, 26, 7, 35, tzinfo=timezone.utc),
    )
    # 60 closed bars (forming excluded), timestamps are the closed-bar opens
    assert len(snap["candles_30m"]) == 60
    assert snap["candles_30m"][-1][0] == pd.Timestamp(df30.index[-2]).strftime("%m-%d %H:%M")
    assert snap["upcoming_high_impact_news_60m"][0]["title"] == "CPI"

    captured = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": json.dumps({"symbols": {
                "EURUSD": {"action": "BUY", "confidence": 75, "entry": 1.0925,
                           "stop_loss": 1.0915, "take_profit": 1.0945, "reason": "شکست و ری‌تست"},
            }})}]}}]}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["body"] = json
        return _Resp()

    monkeypatch.setattr(ai.requests, "post", fake_post)
    out = ai.call_gemini_batch({"EURUSD": snap}, api_key="test-key", model="gemini-4-hydrogen", thinking_level="low")
    assert out["symbols"]["EURUSD"]["action"] == "BUY"
    assert captured["url"].endswith("models/gemini-4-hydrogen:generateContent")
    assert captured["headers"]["x-goog-api-key"] == "test-key"
    assert captured["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert captured["body"]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "low"


def test_ai_validate_decisions_guardrails():
    from strategies.ai_price_action import validate_decisions

    ctx = {"EURUSD": {"live_price": 1.0925, "atr30": 0.0006, "min_confidence": 60}}
    good = {"symbols": {"EURUSD": {"action": "BUY", "confidence": 75, "entry": 1.0925,
                                    "stop_loss": 1.0915, "take_profit": 1.0945, "reason": "x"}}}
    acc = validate_decisions(good, ctx)
    assert len(acc) == 1 and acc[0]["rr_ratio"] == pytest.approx(2.0)

    # NONE / low confidence / wrong-side SL / tiny RR / far entry all rejected
    for mut in (
        {"action": "NONE"},
        {"confidence": 40},
        {"stop_loss": 1.0935},
        {"take_profit": 1.0930},
        {"entry": 1.0955},
        {"stop_loss": 1.09245},  # SL 0.5 pip < min 8
    ):
        bad = {"symbols": {"EURUSD": {**good["symbols"]["EURUSD"], **mut}}}
        assert validate_decisions(bad, ctx) == [], mut


def test_ai_should_analyze_freshness_and_dedup():
    from strategies.ai_price_action import should_analyze

    close_ts = pd.Timestamp("2026-11-26 07:30:00")
    now = datetime(2026, 11, 26, 7, 38, tzinfo=timezone.utc)
    assert should_analyze(None, close_ts, now) is True
    assert should_analyze(str(close_ts), close_ts, now) is False
    assert should_analyze(None, close_ts, now + timedelta(minutes=30)) is False  # stale >20m


def test_format_ai_signal_label_and_lots():
    from bot.formatter import format_ai_signal

    rec = {"symbol": "EUR/USD", "decimals": 5, "direction": "BUY", "entry": 1.09250,
           "stop_loss": 1.09150, "take_profit": 1.09450, "rr_ratio": 2.0,
           "confidence": 75, "reason": "شکست و ری‌تست", "signal_num": 3, "unit": 0.0001}
    msg = format_ai_signal(rec, {"price": 1.09250})
    assert msg.startswith("🧪 تحلیل تستی گوگل (AI Price Action)")
    assert "0.01:" in msg and "0.03:" in msg and "0.05:" in msg
    assert "10.0 pips" in msg


def test_btc_sweep_engine_sell_rr3_setup():
    from strategies.btc_sweep_engine import scan_btc_sweep_engine

    df = _make_eurusd_indicator_df(300, "1h", bullish=True, start_utc="2026-11-13 00:00:00")
    for _col in ("open", "close", "high", "low", "ema_20", "ema_50", "ema_200", "vwap",
                 "bb_upper", "bb_middle", "bb_lower"):
        df[_col] = df[_col] + 64000.0
    df["atr"] = 400.0
    df["volume"] = 200.0
    prev_hi = float(df.iloc[-50:-2]["high"].max())
    df.iloc[-2, df.columns.get_loc("open")] = prev_hi - 50.0
    df.iloc[-2, df.columns.get_loc("high")] = prev_hi + 100.0
    df.iloc[-2, df.columns.get_loc("close")] = prev_hi - 80.0
    df.iloc[-2, df.columns.get_loc("low")] = prev_hi - 280.0
    df.iloc[-2, df.columns.get_loc("rsi")] = 60.0
    df.iloc[-2, df.columns.get_loc("volume")] = 300.0
    close_px = float(df.iloc[-2]["close"])
    now_eval = (df.index[-2] + pd.Timedelta(minutes=65)).to_pydatetime().replace(tzinfo=timezone.utc)
    sigs, reason = scan_btc_sweep_engine(
        df, live_price=close_px, now_utc=now_eval,
        bid_price=close_px - 5.0, ask_price=close_px + 5.0,
    )
    assert len(sigs) == 1, reason
    sig = sigs[0]
    assert sig.direction == "SELL" and sig.symbol == "BTC/USD"
    assert sig.rr_ratio == 3.0
    assert sig.entry == pytest.approx(close_px - 5.0, abs=0.01)  # SELL filled on Bid
    assert (sig.stop_loss - sig.entry) == pytest.approx(480.0, abs=0.01)  # 1.2 * ATR400


def test_ai_key_levels_guard_rejects_tp_through_major_support():
    from strategies.ai_price_action import build_snapshot, compute_key_levels, validate_decisions

    # Daily frame with a recurring unbroken floor at 1.28000
    idx = pd.date_range("2026-09-01", periods=70, freq="D")
    daily = pd.DataFrame(index=idx)
    daily["open"] = 1.2900
    daily["close"] = 1.2900
    daily["high"] = 1.2920
    daily["low"] = 1.2880
    daily.iloc[10, daily.columns.get_loc("low")] = 1.2800
    daily.iloc[35, daily.columns.get_loc("low")] = 1.2800
    levels = compute_key_levels(daily, live_price=1.29201, decimals=5)
    assert levels["nearest_support_below"] == pytest.approx(1.2800, abs=1e-5)

    ctx = {"GBPUSD": {"live_price": 1.29201, "atr30": 0.0012, "min_confidence": 60,
                      "support_below": 1.2890, "resistance_above": None}}
    base = {"action": "SELL", "confidence": 70, "entry": 1.29207,
            "stop_loss": 1.29450, "take_profit": 1.28880, "reason": "x"}
    assert len(validate_decisions({"symbols": {"GBPUSD": base}}, ctx)) == 1
    through = {**base, "take_profit": 1.28850}  # below support beyond tolerance
    assert validate_decisions({"symbols": {"GBPUSD": through}}, ctx) == []

    df30 = _make_eurusd_indicator_df(120, "30min", bullish=True, start_utc="2026-11-20 00:00:00")
    snap = build_snapshot("EURUSD", df30, df30, {"price": 1.29201}, [], df_daily=daily)
    assert snap["key_levels_daily"]["nearest_support_below"] == pytest.approx(1.2800, abs=1e-5)


def test_btc_and_ai_mongo_persistence_and_dashboard_merge(monkeypatch, tmp_path):
    from data import dashboard_export
    from strategies import scan_runner

    local_ai = tmp_path / "ai_hist.json"
    local_ai.write_text(
        json.dumps([{"id": "ai_1", "symbol": "EUR/USD", "timestamp_utc": "2026-12-12T10:00:00Z", "signal_num": 1}]),
        encoding="utf-8",
    )
    saved_colls = {}
    monkeypatch.setattr(scan_runner, "is_mongo_enabled", lambda: True)
    monkeypatch.setattr(scan_runner, "mongo_load_collection", lambda coll, max_docs=200: saved_colls.get(coll, []))
    monkeypatch.setattr(
        scan_runner,
        "mongo_save_collection",
        lambda coll, items: saved_colls.__setitem__(coll, list(items)) or True,
    )

    loaded = scan_runner._load_collection_with_mongo(str(local_ai), "ai_signals")
    assert len(loaded) == 1 and loaded[0]["id"] == "ai_1"
    assert saved_colls["ai_signals"][0]["id"] == "ai_1"

    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"
    hist_path.write_text(json.dumps({"signals": [], "gbpusd_signals": [], "news": []}), encoding="utf-8")

    indices_payload = {
        "us30_signals": [{"id": "us30_1", "symbol": "US30", "timestamp_utc": "2026-12-10T19:40:39Z"}],
        "btcusd_signals": [{"id": "btc_old", "symbol": "BTCUSD", "timestamp_utc": "2026-12-09T14:01:13Z", "signal_num": 2}],
        "us30_market": {"symbol": "US30", "price": 49142.0},
        "btcusd_market": {"symbol": "BTCUSD", "price": 46768.97},
    }
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "is_mongo_enabled", lambda: True)
    monkeypatch.setattr(dashboard_export, "mongo_load_history", lambda: json.loads(hist_path.read_text(encoding="utf-8")))
    monkeypatch.setattr(dashboard_export, "mongo_save_history", lambda h: True)
    monkeypatch.setattr(dashboard_export, "mongo_load_indices_snapshot", lambda symbols=("US30", "BTCUSD"), max_signals=80: indices_payload)

    df1h = _make_eurusd_indicator_df(60, "1h", bullish=True, start_utc="2026-12-12 00:00:00")
    df5m = _make_eurusd_indicator_df(60, "5min", bullish=True, start_utc="2026-12-13 10:00:00")
    dashboard_export.export_btcusd_dashboard_snapshot(
        price={"price": 48500.0, "bid": 48495.0, "ask": 48505.0, "source": "BINANCE:BTCUSDT"},
        df1h=df1h,
        df5m=df5m,
        btc_signals=[{"id": "btc_new", "symbol": "BTC/USD", "timestamp_utc": "2026-12-13T12:00:00Z", "signal_num": 1}],
        reason="BTC ready",
        risk_info={"spread": 10.0},
    )
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert written["btcusd_market"]["price"] == 48500.0
    assert [s["id"] for s in written["btcusd_signals"]] == ["btc_new", "btc_old"]
    assert written["btcusd_signals"][0]["symbol"] == "BTCUSD"


def test_ai_thought_parts_ignored_and_pages_deploy_throttled(monkeypatch):
    from strategies import ai_price_action as ai

    class _FakeResp:
        status_code = 200
        def json(self):
            return {
                "candidates": [{
                    "content": {
                        "parts": [
                            {"thought": True, "text": "Let me analyze the chart carefully..."},
                            {"text": '{"symbols":{"EURUSD":{"action":"NONE","confidence":40,"entry":1.08,"stop_loss":1.08,"take_profit":1.08,"reason":"رنج"}}}'},
                        ]
                    }
                }]
            }

    monkeypatch.setattr(ai.requests, "post", lambda *a, **kw: _FakeResp())
    parsed = ai.call_gemini_batch({"EURUSD": {"symbol": "EUR/USD"}}, api_key="k", model="gemini-3.1-flash-lite")
    assert parsed["symbols"]["EURUSD"]["action"] == "NONE"

    accepted, summary = ai.validate_decisions_with_reasons(
        parsed,
        {"EURUSD": {"live_price": 1.08, "atr30": 0.001, "min_confidence": 60}},
    )
    assert accepted == []
    assert "NONE(conf=40)" in summary["EURUSD"]

    state = {}
    t0 = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    assert scan_once._should_deploy_dashboard(state, t0, has_trade_event=False) is True
    assert scan_once._should_deploy_dashboard(state, t0 + timedelta(minutes=5), has_trade_event=False) is False
    assert scan_once._should_deploy_dashboard(state, t0 + timedelta(minutes=10), has_trade_event=False) is False
    # Immediate deploy when a signal or TP/SL/BE event occurs
    assert scan_once._should_deploy_dashboard(state, t0 + timedelta(minutes=10), has_trade_event=True) is True
    # Next quiet scan 5m later is throttled, 15m later deploys
    assert scan_once._should_deploy_dashboard(state, t0 + timedelta(minutes=15), has_trade_event=False) is False
    assert scan_once._should_deploy_dashboard(state, t0 + timedelta(minutes=25), has_trade_event=False) is True


def test_btc_and_ai_daily_weekly_report_sections(monkeypatch, tmp_path):
    from data import dashboard_export
    from strategies import weekly_report

    hist_path = tmp_path / "dash_hist.json"
    out_path = tmp_path / "dash_out.json"
    state_path = tmp_path / "state_fx.json"
    hist_path.write_text(
        json.dumps(
            {
                "signals": [],
                "gbpusd_signals": [],
                "btcusd_signals": [
                    {
                        "id": "btc_win",
                        "symbol": "BTCUSD",
                        "decimals": 2,
                        "signal_num": 1,
                        "timestamp_utc": "2026-12-14T10:00:00Z",
                        "direction": "BUY",
                        "entry": 47000.0,
                        "stop_loss": 46600.0,
                        "take_profit": 48000.0,
                        "rr_ratio": 2.5,
                        "commission_pips": 10.0,
                        "auto_outcome": "TP_HIT",
                    }
                ],
                "ai_signals": [
                    {
                        "id": "ai_eur_win",
                        "symbol": "EUR/USD",
                        "decimals": 5,
                        "signal_num": 1,
                        "timestamp_utc": "2026-12-14T11:00:00Z",
                        "direction": "BUY",
                        "entry": 1.08000,
                        "stop_loss": 1.07900,
                        "take_profit": 1.08200,
                        "rr_ratio": 2.0,
                        "commission_pips": 0.6,
                        "auto_outcome": "TP_HIT",
                    },
                    {
                        "id": "ai_btc_loss",
                        "symbol": "BTC/USD",
                        "decimals": 2,
                        "signal_num": 2,
                        "timestamp_utc": "2026-12-14T12:00:00Z",
                        "direction": "SELL",
                        "entry": 47000.0,
                        "stop_loss": 47300.0,
                        "take_profit": 46400.0,
                        "rr_ratio": 2.0,
                        "commission_pips": 10.0,
                        "auto_outcome": "SL_HIT",
                    },
                ],
                "news": [],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(hist_path))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_path)
    monkeypatch.setattr(dashboard_export, "is_mongo_enabled", lambda: False)
    monkeypatch.setattr(scan_once, "ENABLE_EURUSD_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_GOLD_SIGNALS", False)
    monkeypatch.setattr(scan_once, "ENABLE_GBPUSD_SIGNALS", True)
    monkeypatch.setattr(scan_once, "ENABLE_AI_SIGNALS", True)
    monkeypatch.setattr(scan_once, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(scan_once, "get_eurusd_price", lambda: {"price": 1.08100, "change_24h": 0.1, "source": "TEST"})
    monkeypatch.setattr(scan_once, "get_eurusd_5m", lambda limit=1500: pd.DataFrame())
    monkeypatch.setattr(scan_once, "get_gbpusd_5m", lambda limit=1500: pd.DataFrame())
    monkeypatch.setattr(scan_once, "refresh_dashboard_from_cache", lambda price=None: False)

    dec15_0005 = config.TIMEZONE.localize(datetime(2026, 12, 15, 0, 5))
    btc_daily = weekly_report.generate_live_daily_stats(symbol="BTCUSD", now=dec15_0005)
    assert btc_daily["tp_count"] == 1
    assert btc_daily["lot_breakdown"][0]["net_usd"] == 9.90  # ($1000 - $10 comm) * 0.01

    ai_daily = weekly_report.generate_live_ai_stats(now=dec15_0005)
    assert ai_daily["tp_count"] == 1 and ai_daily["sl_count"] == 1
    # EUR +19.4p * $0.10 = +$1.94 ; BTC -310 * $0.01 = -$3.10 => -$1.16
    assert ai_daily["lot_breakdown"][0]["net_usd"] == pytest.approx(-1.16, abs=0.01)

    sent = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    bot.send_message.side_effect = lambda msg, **kw: sent.append(msg) or True

    scan_once.send_sleep_if_needed(bot, load_state(str(state_path)), now=dec15_0005, state_path=str(state_path))
    scan_once.send_weekly_report_if_needed(bot, load_state(str(state_path)), now=dec15_0005, state_path=str(state_path), force=True)
    assert len(sent) == 2
    for report_msg in sent:
        assert "سویپ نقدینگی BTC (BTCUSD)" in report_msg
        assert "تحلیل تستی گوگل (AI Price Action)" in report_msg
        assert "+$9.90" in report_msg


def _make_gold_pb_frames(now_utc: datetime, bullish: bool = True, eur_aligned: bool = True, adx_val: float = 30.0):
    """Build synthetic M15/1H Gold + 1H EUR frames matching PB_LIMIT_EUR25 closed-bar logic."""
    # Closed 15M bar is iloc[-2]; timestamp open = now_utc - 15m (bar close = now_utc)
    open_15 = now_utc.replace(tzinfo=None) - timedelta(minutes=15)
    idx15 = pd.date_range(end=open_15 + timedelta(minutes=15), periods=60, freq="15min")
    base = 2650.0
    atr_val = 4.0
    df15 = pd.DataFrame(
        {
            "open": base,
            "high": base + 1.0,
            "low": base - 1.0,
            "close": base,
            "volume": 500.0,
            "ema_20": base,
            "vwap": base - 2.0 if bullish else base + 2.0,
            "atr": atr_val,
        },
        index=idx15,
    )
    # Closed pullback bar (iloc[-2]) & swing3 window (iloc[-4:-1])
    if bullish:
        df15.iloc[-4:-1, df15.columns.get_loc("low")] = base - 2.4
        df15.iloc[-2, df15.columns.get_loc("low")] = base + 0.3
        df15.iloc[-2, df15.columns.get_loc("close")] = base + 1.5
    else:
        df15.iloc[-4:-1, df15.columns.get_loc("high")] = base + 2.4
        df15.iloc[-2, df15.columns.get_loc("high")] = base - 0.3
        df15.iloc[-2, df15.columns.get_loc("close")] = base - 1.5

    open_1h = now_utc.replace(tzinfo=None).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    idx1h = pd.date_range(end=open_1h + timedelta(hours=1), periods=220, freq="1h")
    if bullish:
        df1h = pd.DataFrame(
            {"open": base, "high": base + 2.0, "low": base - 2.0, "close": base + 10.0, "ema_50": base + 4.0, "ema_200": base - 10.0, "adx": adx_val},
            index=idx1h,
        )
    else:
        df1h = pd.DataFrame(
            {"open": base, "high": base + 2.0, "low": base - 2.0, "close": base - 10.0, "ema_50": base - 4.0, "ema_200": base + 10.0, "adx": adx_val},
            index=idx1h,
        )

    eur_up = bullish if eur_aligned else (not bullish)
    eur_df1h = pd.DataFrame(
        {
            "open": 1.08,
            "high": 1.081,
            "low": 1.079,
            "close": 1.085 if eur_up else 1.075,
            "ema_50": 1.080,
        },
        index=idx1h,
    )
    return df15, df1h, eur_df1h


def test_gold_pb_engine_geometry_eur_confirm_and_session_windows():
    from strategies.gold_pb_engine import scan_gold_pb_engine

    # 2026-12-14 08:00 UTC -> closed 15M open = 07:45 UTC (inside 07-09 window)
    t_ok = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)
    df15, df1h, eur1h = _make_gold_pb_frames(t_ok, bullish=True, eur_aligned=True, adx_val=28.0)
    sigs, _, _ = scan_gold_pb_engine(df15, df1h, eur1h, live_price=2651.5, now_utc=t_ok)
    assert len(sigs) == 1
    s = sigs[0]
    assert s.direction == "BUY"
    assert s.order_type == "LIMIT" and s.valid_minutes == 30
    assert s.entry == pytest.approx(2650.0)
    assert s.stop_loss == pytest.approx(2650.0 - 2.4 - 0.15 * 4.0)  # 2647.0
    assert s.take_profit == pytest.approx(2650.0 + 2.0 * 3.0)       # 2656.0
    assert s.rr_ratio == 2.0

    # EUR opposite direction vetoes Gold BUY
    _, _, eur_bad = _make_gold_pb_frames(t_ok, bullish=True, eur_aligned=False, adx_val=28.0)
    sigs_veto, _, reason_veto = scan_gold_pb_engine(df15, df1h, eur_bad, live_price=2651.5, now_utc=t_ok)
    assert sigs_veto == [] and "EUR/USD" in reason_veto

    # ADX < 25 vetoes
    _, df1h_weak, _ = _make_gold_pb_frames(t_ok, bullish=True, eur_aligned=True, adx_val=22.0)
    sigs_weak, _, _ = scan_gold_pb_engine(df15, df1h_weak, eur1h, live_price=2651.5, now_utc=t_ok)
    assert sigs_weak == []

    # Outside session window (09:00-11:00 UTC excluded)
    t_off = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    df15_off, df1h_off, eur_off = _make_gold_pb_frames(t_off, bullish=False, eur_aligned=True, adx_val=28.0)
    sigs_off, _, _ = scan_gold_pb_engine(df15_off, df1h_off, eur_off, live_price=2648.5, now_utc=t_off)
    assert sigs_off == []


def test_gold_limit_lifecycle_fill_tp_expiry_and_tehran_flat():
    from data.dashboard_export import _evaluate_open_signals

    # A) Pending -> Filled -> TP_HIT (only evaluates SL/TP after fill)
    sig_tp = {
        "id": "xau_tp", "symbol": "XAU/USD", "decimals": 2, "signal_num": 1,
        "timestamp_utc": "2026-12-14T12:00:00Z", "expires_utc": "2026-12-14T12:30:00Z",
        "order_type": "LIMIT", "limit_status": "PENDING", "intraday_flat": True,
        "direction": "BUY", "entry": 2650.0, "stop_loss": 2647.0, "take_profit": 2656.0,
        "rr_ratio": 2.0, "auto_outcome": "OPEN", "spread_pips": 0.10,
    }
    # B) Pending -> EXPIRED (30m expires before pulling back to 2650)
    sig_exp = {
        "id": "xau_exp", "symbol": "XAU/USD", "decimals": 2, "signal_num": 2,
        "timestamp_utc": "2026-12-14T12:00:00Z", "expires_utc": "2026-12-14T12:30:00Z",
        "order_type": "LIMIT", "limit_status": "PENDING", "intraday_flat": True,
        "direction": "BUY", "entry": 2645.0, "stop_loss": 2642.0, "take_profit": 2651.0,
        "rr_ratio": 2.0, "auto_outcome": "OPEN", "spread_pips": 0.10,
    }
    # C) Filled -> intraday flat at 23:55 Tehran (20:25 UTC)
    sig_flat = {
        "id": "xau_flat", "symbol": "XAU/USD", "decimals": 2, "signal_num": 3,
        "timestamp_utc": "2026-12-14T16:45:00Z", "expires_utc": "2026-12-14T17:15:00Z",
        "order_type": "LIMIT", "limit_status": "PENDING", "intraday_flat": True,
        "direction": "BUY", "entry": 2650.0, "stop_loss": 2640.0, "take_profit": 2670.0,
        "rr_ratio": 2.0, "auto_outcome": "OPEN", "spread_pips": 0.10,
    }
    bars = pd.DataFrame(
        {
            "open":  [2651.2, 2650.8, 2654.0, 2650.5, 2653.0],
            "high":  [2651.5, 2652.0, 2656.5, 2652.0, 2653.5],
            "low":   [2649.8, 2650.2, 2651.0, 2649.7, 2652.5],
            "close": [2650.8, 2651.8, 2656.1, 2651.5, 2653.1],
        },
        index=pd.to_datetime([
            "2026-12-14T12:05:00",  # fills sig_tp (2649.8 + 0.10 <= 2650.0); misses sig_exp (2645)
            "2026-12-14T12:15:00",
            "2026-12-14T12:35:00",  # TP hit for sig_tp AND >= expires_utc for sig_exp
            "2026-12-14T16:50:00",  # fills sig_flat
            "2026-12-14T20:25:00",  # 23:55 Tehran -> TIME_EXIT at open 2653.0
        ]),
    )
    events = _evaluate_open_signals([sig_tp, sig_exp, sig_flat], bars, active_symbol="XAU/USD")
    ev_types = [(e["signal"]["id"], e["type"]) for e in events]
    assert sig_tp["limit_status"] == "FILLED" and sig_tp["auto_outcome"] == "TP_HIT"
    assert sig_exp["limit_status"] == "EXPIRED" and sig_exp["auto_outcome"] == "EXPIRED"
    assert sig_flat["auto_outcome"] == "TIME_EXIT" and sig_flat["exit_price"] == 2653.0
    assert ("xau_tp", "LIMIT_FILLED") in ev_types and ("xau_tp", "TP_HIT") in ev_types
    assert ("xau_exp", "LIMIT_EXPIRED") in ev_types
    assert ("xau_flat", "TIME_EXIT") in ev_types


def test_gold_pb_scan_runner_blocks_spread_suppresses_be1r_and_persists_mongo(monkeypatch, tmp_path):
    import strategies.scan_runner as scan_runner
    import data.dashboard_export as dashboard_export

    state_file = tmp_path / "state_xauusd.json"
    hist_file = tmp_path / "xauusd_history.json"
    out_file = tmp_path / "dashboard_data.json"
    dash_hist = tmp_path / "dashboard_history.json"
    saved_mongo = {}

    monkeypatch.setattr(scan_runner, "ENABLE_GOLD_PB_SIGNALS", True)
    monkeypatch.setattr(scan_runner, "GOLD_PB_STATE_FILE", str(state_file))
    monkeypatch.setattr(scan_runner, "GOLD_PB_HISTORY_FILE", str(hist_file))
    monkeypatch.setattr(scan_runner, "is_mongo_enabled", lambda: True)
    monkeypatch.setattr(scan_runner, "mongo_load_collection", lambda coll, max_docs=200: list(saved_mongo.get(coll, [])))
    monkeypatch.setattr(scan_runner, "mongo_save_collection", lambda coll, items: saved_mongo.__setitem__(coll, list(items)) or True)
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(dash_hist))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", out_file)
    monkeypatch.setattr(dashboard_export, "is_mongo_enabled", lambda: False)
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])

    now_utc = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    open_1h = now_utc.replace(tzinfo=None).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    idx1h = pd.date_range(end=open_1h + timedelta(hours=1), periods=220, freq="1h")
    c_1h = pd.Series([2580.0 + 0.35 * i for i in range(220)], index=idx1h)
    df1h = pd.DataFrame(
        {"open": c_1h - 0.2, "high": c_1h + 0.8, "low": c_1h - 0.5, "close": c_1h, "volume": 1000.0},
        index=idx1h,
    )
    eur_c = pd.Series([1.070 + 0.0001 * i for i in range(220)], index=idx1h)
    eur1h = pd.DataFrame(
        {"open": eur_c - 0.0001, "high": eur_c + 0.0003, "low": eur_c - 0.0002, "close": eur_c, "volume": 500.0},
        index=idx1h,
    )

    open_15 = now_utc.replace(tzinfo=None) - timedelta(minutes=15)
    idx15 = pd.date_range(end=open_15 + timedelta(minutes=15), periods=120, freq="15min")
    # Climb steadily so VWAP stays below close, then iloc[-2] dips into EMA20 & closes higher
    c_15 = [2630.0 + 0.22 * i for i in range(120)]
    h_15 = [c + 0.6 for c in c_15]
    l_15 = [c - 0.6 for c in c_15]
    c_15[-2] = c_15[-3] + 1.0
    h_15[-2] = c_15[-2] + 0.4
    l_15[-2] = c_15[-3] - 3.0  # sweeps down cleanly through EMA20 (~2654) while risk remains inside [0.5*ATR, 1.6*ATR]
    df15 = pd.DataFrame(
        {"open": c_15, "high": h_15, "low": l_15, "close": c_15, "volume": 400.0},
        index=idx15,
    )

    live_px = float(c_15[-2])
    df5 = pd.DataFrame(
        {"open": [live_px - 0.2], "high": [live_px + 0.3], "low": [live_px - 0.3], "close": [live_px], "volume": [100]},
        index=pd.to_datetime(["2026-12-14T11:55:00"]),
    )
    monkeypatch.setattr(scan_runner, "get_gold_15m", lambda: df15)
    monkeypatch.setattr(scan_runner, "get_gold_1h", lambda: df1h)
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda limit=400: df5)
    monkeypatch.setattr(scan_runner, "get_eurusd_1h", lambda: eur1h)

    sent = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_scan_inline_keyboard.return_value = {}
    bot.get_main_keyboard.return_value = {}
    bot.send_message.side_effect = lambda msg, **kw: sent.append(msg) or True

    # 1) High Gold spread ($1.20 > $0.60) must block entry
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": live_px, "bid": live_px - 0.6, "ask": live_px + 0.6, "change_24h": 0.2, "source": "OANDA:XAUUSD"})
    scan_runner.run_gold_pb_scan(bot, is_manual=False, now=now_utc)
    assert sent == []

    # 2) Tight spread ($0.15) emits BUY LIMIT order and persists xauusd_signals
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": live_px, "bid": live_px - 0.08, "ask": live_px + 0.07, "change_24h": 0.2, "source": "OANDA:XAUUSD"})
    scan_runner.run_gold_pb_scan(bot, is_manual=False, now=now_utc)
    assert len(sent) == 1
    assert "BUY LIMIT" in sent[0] and "30 دقیقه" in sent[0]
    assert len(saved_mongo.get("xauusd_signals", [])) == 1
    dash = json.loads(out_file.read_text(encoding="utf-8"))
    assert dash["xauusd_market"]["symbol"] == "XAU/USD"
    emitted = dash["xauusd_signals"][0]
    assert emitted["order_type"] == "LIMIT"
    lim_px = float(emitted["entry"])
    sl_px = float(emitted["stop_loss"])
    risk_1r = lim_px - sl_px

    # 3) Next scan hits fill + +1R move (below TP): LIMIT_FILLED alerts, BREAKEVEN_1R is suppressed!
    sent.clear()
    df5_next = pd.DataFrame(
        {
            "open":  [lim_px + 0.6, lim_px + 0.1, lim_px + 1.1 * risk_1r],
            "high":  [lim_px + 0.8, lim_px + 1.2 * risk_1r, lim_px + 1.3 * risk_1r],
            "low":   [lim_px - 0.3, lim_px + 0.05, lim_px + 0.9 * risk_1r],
            "close": [lim_px + 0.1, lim_px + 1.1 * risk_1r, lim_px + 1.2 * risk_1r],
            "volume": [100, 100, 100],
        },
        index=pd.to_datetime(["2026-12-14T12:05:00", "2026-12-14T12:10:00", "2026-12-14T12:15:00"]),
    )
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda limit=400: df5_next)
    scan_runner.run_gold_pb_scan(bot, is_manual=False, now=now_utc + timedelta(minutes=15))
    assert any("فعال شد" in m for m in sent)
    assert not any("Break Even" in m or "ریسک‌فری" in m for m in sent)


def test_gold_weekly_report_excludes_expired_and_calculates_time_exit_lot_pnl():
    from strategies.weekly_report import compute_weekly_stats

    now_utc = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    signals = [
        {
            "id": "x1", "symbol": "XAU/USD", "timestamp_utc": "2026-12-15T12:00:00Z",
            "direction": "BUY", "entry": 2650.0, "stop_loss": 2647.0, "take_profit": 2656.0,
            "rr_ratio": 2.0, "commission_pips": 0.07, "auto_outcome": "TP_HIT", "be_outcome": "TP_HIT",
        },
        {
            "id": "x2", "symbol": "XAU/USD", "timestamp_utc": "2026-12-15T14:00:00Z",
            "direction": "BUY", "entry": 2650.0, "stop_loss": 2646.0, "take_profit": 2658.0,
            "rr_ratio": 2.0, "commission_pips": 0.07, "auto_outcome": "EXPIRED", "be_outcome": "EXPIRED",
        },
        {
            "id": "x3", "symbol": "XAU/USD", "timestamp_utc": "2026-12-16T08:00:00Z",
            "direction": "SELL", "entry": 2660.0, "stop_loss": 2664.0, "take_profit": 2652.0,
            "rr_ratio": 2.0, "commission_pips": 0.07, "auto_outcome": "TIME_EXIT", "exit_price": 2658.0,
        },
    ]
    st = compute_weekly_stats(signals, symbol="XAU/USD", now_utc=now_utc, use_be_outcome=False, commission_pips=0.07)
    assert st["expired_count"] == 1
    assert st["total"] == 2 and st["tp_count"] == 2 and st["sl_count"] == 0
    # x1: ($6.00 - $0.07) = $5.93; x3: ($2.00 - $0.07) = $1.93 => $7.86 at 0.01 lot ($100 * 0.01 = $1/$1 move)
    assert st["lot_breakdown"][0]["net_usd"] == pytest.approx(7.86, abs=0.01)


def test_cloudflare_ai_batch_reasoning_and_gemini_fallback(monkeypatch, tmp_path):
    from strategies import ai_price_action as ai
    import strategies.scan_runner as scan_runner
    from bot.formatter import format_ai_signal

    calls = []

    class _FakeCFResp:
        def __init__(self, code, payload):
            self.status_code = code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    def fake_post(url, json=None, headers=None, timeout=90):
        calls.append((url, json, headers))
        if len(calls) == 1:
            # First attempt uses strict json_schema; simulate 400 fallback to json_object
            return _FakeCFResp(400, {"errors": [{"message": "json_schema unsupported"}]})
        return _FakeCFResp(
            200,
            {
                "choices": [{
                    "message": {
                        "content": '<think>Analyzing structure...</think>\n```json\n{"symbols":{"EURUSD":{"action":"BUY","confidence":78,"entry":1.0850,"stop_loss":1.0835,"take_profit":1.0880,"reason":"تست کلادفلر"}}}\n```'
                    }
                }]
            },
        )

    monkeypatch.setattr(ai.requests, "post", fake_post)
    parsed = ai.call_cloudflare_batch(
        {"EURUSD": {"symbol": "EUR/USD"}},
        api_token="tok-cf",
        account_id="acc-123",
        model="@cf/qwen/qwen3.8-27b",
        reasoning_effort="low",
    )
    assert parsed["symbols"]["EURUSD"]["action"] == "BUY"
    assert len(calls) == 2
    assert calls[0][0] == "https://api.cloudflare.com/client/v4/accounts/acc-123/ai/v1/chat/completions"
    assert calls[0][1]["model"] == "@cf/qwen/qwen3.8-27b"
    assert calls[0][1]["reasoning_effort"] == "low"
    assert calls[0][1]["response_format"]["type"] == "json_schema"
    assert calls[1][1]["response_format"]["type"] == "json_object"

    msg_cf = format_ai_signal(
        {
            "symbol": "EUR/USD", "decimals": 5, "direction": "BUY",
            "entry": 1.0850, "stop_loss": 1.0835, "take_profit": 1.0880,
            "rr_ratio": 2.0, "confidence": 78, "reason": "تست", "signal_num": 1,
            "unit": 0.0001, "ai_provider": "cloudflare", "ai_model": "@cf/qwen/qwen3.8-27b",
        },
        {"price": 1.0850},
    )
    assert msg_cf.startswith("🧪 تحلیل تستی کلادفلر (@cf/qwen/qwen3.8-27b)")

    # Test scan_runner automatic fallback to Gemini if Cloudflare errors (e.g. 10k neurons exhausted)
    now_utc = datetime(2026, 12, 14, 12, 5, tzinfo=timezone.utc)
    open_30 = datetime(2026, 12, 14, 11, 30)
    idx30 = pd.date_range(end=open_30 + timedelta(minutes=30), periods=70, freq="30min")
    df30 = pd.DataFrame(
        {"open": 1.084, "high": 1.086, "low": 1.083, "close": 1.085, "volume": 100.0},
        index=idx30,
    )
    idx1h = pd.date_range(end=datetime(2026, 12, 14, 12, 0), periods=220, freq="1h")
    df1h = pd.DataFrame(
        {"open": 1.084, "high": 1.086, "low": 1.083, "close": 1.085, "volume": 100.0},
        index=idx1h,
    )
    monkeypatch.setattr(scan_runner, "ENABLE_AI_SIGNALS", True)
    monkeypatch.setattr(scan_runner, "AI_PROVIDER", "")
    monkeypatch.setattr(scan_runner, "CLOUDFLARE_API_TOKEN", "tok-cf")
    monkeypatch.setattr(scan_runner, "CLOUDFLARE_ACCOUNT_ID", "acc-123")
    monkeypatch.setattr(scan_runner, "CLOUDFLARE_AI_MODEL", "@cf/qwen/qwen3.8-27b")
    monkeypatch.setattr(scan_runner, "GEMINI_API_KEY", "gem-key")
    monkeypatch.setattr(scan_runner, "AI_STATE_FILE", str(tmp_path / "state_ai.json"))
    monkeypatch.setattr(scan_runner, "AI_HISTORY_FILE", str(tmp_path / "ai_history.json"))
    monkeypatch.setattr(scan_runner, "is_mongo_enabled", lambda: False)
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])
    monkeypatch.setattr(scan_runner, "get_eurusd_30m", lambda: df30)
    monkeypatch.setattr(scan_runner, "get_eurusd_1h", lambda limit=1500: df1h)
    monkeypatch.setattr(scan_runner, "get_eurusd_price", lambda: {"price": 1.0850, "bid": 1.08499, "ask": 1.08501})
    monkeypatch.setattr(scan_runner, "get_gbpusd_price", lambda: (_ for _ in ()).throw(RuntimeError("skip")))
    monkeypatch.setattr(scan_runner, "get_btc_price", lambda: (_ for _ in ()).throw(RuntimeError("skip")))
    monkeypatch.setattr(scan_runner, "call_cloudflare_batch", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("10k neurons exceeded")))
    monkeypatch.setattr(
        scan_runner,
        "call_gemini_batch",
        lambda *a, **kw: {"symbols": {"EURUSD": {"action": "NONE", "confidence": 20, "entry": 1.085, "stop_loss": 1.085, "take_profit": 1.085, "reason": "رنج"}}},
    )

    bot = MagicMock(spec=TelegramBot)
    bot.get_main_keyboard.return_value = {}
    scan_runner.run_ai_scan(bot, is_manual=False, now=now_utc)
    saved_state = json.loads((tmp_path / "state_ai.json").read_text(encoding="utf-8"))
    assert "[gemini]" in saved_state["last_status_detail"]


def test_gold_sr_flip_1h_and_mom_15m_causal_engines():
    from strategies.gold_sr_flip_engine import scan_gold_mom_15m, scan_gold_sr_flip_1h

    now_utc = datetime(2026, 12, 15, 12, 10, tzinfo=timezone.utc)
    # 4H bars: closed 4H bar at 08:00 (closes 12:00), plus forming 12:00 bar below EMA50 (must be ignored!)
    idx4 = pd.date_range(end=datetime(2026, 12, 15, 12, 0), periods=70, freq="4h")
    c4 = [2600.0 + 0.8 * i for i in range(70)]
    c4[-1] = 2500.0  # forming 12:00 bar crashes below EMA50 — causal check must ignore this!
    df4h = pd.DataFrame(
        {
            "open": [x - 1.0 for x in c4],
            "high": [x + 2.0 for x in c4],
            "low": [x - 2.0 for x in c4],
            "close": c4,
            "ema_50": [2615.0] * 70,
        },
        index=idx4,
    )

    # 1H bars: open_1h=11:00 (closed at 12:00), live bar=12:00
    idx1 = pd.date_range(end=datetime(2026, 12, 15, 12, 0), periods=90, freq="1h")
    c1 = [2620.0 + 0.1 * i for i in range(90)]
    o1 = [x - 0.5 for x in c1]
    h1 = [x + 1.0 for x in c1]
    l1 = [x - 1.0 for x in c1]
    # Construct a clear resistance pivot at index -15 (high=2632, confirmed at -10),
    # broken above at -6 (close=2637 > zone_upper ~2633), then iloc[-2] pulls back into [2631..2633] and bounces
    h1[-15] = 2632.0
    c1[-15] = 2630.5
    for k in range(-20, -10):
        if k != -15:
            h1[k] = min(h1[k], 2628.0)
    # Breakout above 2632 + 0.25*ATR (~2632.7)
    o1[-6], h1[-6], l1[-6], c1[-6] = 2629.0, 2638.0, 2628.5, 2637.0
    for k in range(-5, -2):
        o1[k], h1[k], l1[k], c1[k] = 2637.0, 2638.5, 2635.5, 2636.5
    # Signal bar iloc[-2]: sweeps into zone ~2632, closes bullish at 2637.0 (> 2632.7 & > prev close 2636.5)
    o1[-2], h1[-2], l1[-2], c1[-2] = 2635.5, 2637.5, 2631.8, 2637.0
    df1h = pd.DataFrame(
        {
            "open": o1, "high": h1, "low": l1, "close": c1,
            "atr": [3.0] * 90, "adx": [24.0] * 90, "ema_50": [2625.0] * 90,
        },
        index=idx1,
    )
    sr_sigs, sr_reason = scan_gold_sr_flip_1h(
        df1h, df4h, live_price=2637.1, now_utc=now_utc, bid_price=2637.0, ask_price=2637.2
    )
    assert len(sr_sigs) == 1, sr_reason
    assert sr_sigs[0].direction == "BUY"
    assert sr_sigs[0].rr_ratio == 3.0
    assert sr_sigs[0].order_type == "MARKET"
    assert sr_sigs[0].entry == 2637.2

    # Candidate #2 (15m): open=11:45 (closed at 12:00), live bar=12:00
    idx15 = pd.date_range(end=datetime(2026, 12, 15, 12, 0), periods=80, freq="15min")
    c15 = [2634.0] * 80
    o15 = [2633.5] * 80
    h15 = [2635.0] * 80
    l15 = [2633.0] * 80
    o15[-2], h15[-2], l15[-2], c15[-2] = 2633.0, 2637.0, 2631.5, 2636.5
    df15 = pd.DataFrame(
        {
            "open": o15, "high": h15, "low": l15, "close": c15,
            "ema_20": [2632.0] * 80, "ema_50": [2628.0] * 80, "vwap": [2629.0] * 80,
            "atr": [4.0] * 80, "adx": [23.0] * 80,
        },
        index=idx15,
    )
    m15_sigs, m15_reason = scan_gold_mom_15m(
        df15, df4h, live_price=2636.6, now_utc=now_utc, bid_price=2636.5, ask_price=2636.7, spread_usd=0.20
    )
    assert len(m15_sigs) == 1, m15_reason
    assert m15_sigs[0].direction == "BUY"
    assert m15_sigs[0].rr_ratio == 2.5
    assert m15_sigs[0].order_type == "MARKET"

    # ADX < 20 must veto Candidate #2
    df15_weak = df15.copy()
    df15_weak["adx"] = 18.0
    m15_veto, _ = scan_gold_mom_15m(df15_weak, df4h, live_price=2636.6, now_utc=now_utc)
    assert m15_veto == []


def test_run_gold_pb_scan_runs_both_new_engines_independently(monkeypatch, tmp_path):
    import strategies.scan_runner as scan_runner
    import data.dashboard_export as dashboard_export
    from strategies.signals import TradingSignal

    monkeypatch.setattr(scan_runner, "ENABLE_GOLD_PB_SIGNALS", False)
    monkeypatch.setattr(scan_runner, "ENABLE_GOLD_SR_FLIP_SIGNALS", True)
    monkeypatch.setattr(scan_runner, "ENABLE_GOLD_MOM15_SIGNALS", True)
    monkeypatch.setattr(scan_runner, "GOLD_PB_STATE_FILE", str(tmp_path / "state_xauusd.json"))
    monkeypatch.setattr(scan_runner, "GOLD_PB_HISTORY_FILE", str(tmp_path / "xauusd_history.json"))
    monkeypatch.setattr(scan_runner, "is_mongo_enabled", lambda: False)
    monkeypatch.setattr(dashboard_export, "HISTORY_FILE", str(tmp_path / "dash_hist.json"))
    monkeypatch.setattr(dashboard_export, "OUTPUT_JSON_PATH", tmp_path / "dash.json")
    monkeypatch.setattr(dashboard_export, "is_mongo_enabled", lambda: False)
    monkeypatch.setattr(scan_runner, "get_economic_calendar", lambda: [])

    now_utc = datetime(2026, 12, 15, 12, 5, tzinfo=timezone.utc)
    dummy_df = pd.DataFrame(
        {"open": [2635.0], "high": [2637.0], "low": [2634.0], "close": [2636.0], "volume": [100.0]},
        index=pd.to_datetime(["2026-12-15T12:00:00"]),
    )
    monkeypatch.setattr(scan_runner, "calculate_indicators", lambda d: d)
    monkeypatch.setattr(scan_runner, "get_gold_1h", lambda: dummy_df)
    monkeypatch.setattr(scan_runner, "get_gold_15m", lambda: dummy_df)
    monkeypatch.setattr(scan_runner, "get_gold_4h", lambda: dummy_df)
    monkeypatch.setattr(scan_runner, "get_gold_5m", lambda limit=400: dummy_df)
    monkeypatch.setattr(scan_runner, "get_gold_price", lambda: {"price": 2636.0, "bid": 2635.9, "ask": 2636.1, "change_24h": 0.1, "source": "TEST"})

    sig_1h = TradingSignal(
        direction="BUY", entry=2636.1, stop_loss=2630.0, take_profit=2654.4, rr_ratio=3.0,
        win_probability=31.0, timeframe="1H + 4H EMA50",
        strategy_name=scan_runner.GOLD_SR_FLIP_STRATEGY_NAME, candle_ts="2026-12-15 11:00:00",
        symbol="XAU/USD", decimals=2, order_type="MARKET",
    )
    sig_15m = TradingSignal(
        direction="BUY", entry=2636.1, stop_loss=2631.1, take_profit=2648.6, rr_ratio=2.5,
        win_probability=32.0, timeframe="15M + 4H EMA50",
        strategy_name=scan_runner.GOLD_MOM15_STRATEGY_NAME, candle_ts="2026-12-15 11:45:00",
        symbol="XAU/USD", decimals=2, order_type="MARKET",
    )
    monkeypatch.setattr(scan_runner, "scan_gold_sr_flip_1h", lambda **kw: ([sig_1h], "ok"))
    monkeypatch.setattr(scan_runner, "scan_gold_mom_15m", lambda **kw: ([sig_15m], "ok"))

    sent = []
    bot = MagicMock(spec=TelegramBot)
    bot.get_scan_inline_keyboard.return_value = {}
    bot.get_main_keyboard.return_value = {}
    bot.send_message.side_effect = lambda msg, **kw: sent.append(msg) or True

    scan_runner.run_gold_pb_scan(bot, is_manual=False, now=now_utc)
    assert len(sent) == 2
    assert any("S/R Flip" in m for m in sent)
    assert any("پولبک مومنتوم طلا" in m for m in sent)

    hist = json.loads((tmp_path / "xauusd_history.json").read_text(encoding="utf-8"))
    assert all(r["order_type"] == "MARKET" and r["intraday_flat"] is False for r in hist)

    # Next scan: same engines already have OPEN trades -> must not duplicate!
    sent.clear()
    sig_15m_next = TradingSignal(
        direction="SELL", entry=2635.9, stop_loss=2640.9, take_profit=2623.4, rr_ratio=2.5,
        win_probability=32.0, timeframe="15M + 4H EMA50",
        strategy_name=scan_runner.GOLD_MOM15_STRATEGY_NAME, candle_ts="2026-12-15 12:00:00",
        symbol="XAU/USD", decimals=2, order_type="MARKET",
    )
    monkeypatch.setattr(scan_runner, "scan_gold_sr_flip_1h", lambda **kw: ([], "wait"))
    monkeypatch.setattr(scan_runner, "scan_gold_mom_15m", lambda **kw: ([sig_15m_next], "ok"))
    scan_runner.run_gold_pb_scan(bot, is_manual=False, now=now_utc + timedelta(minutes=15))
    assert sent == []
