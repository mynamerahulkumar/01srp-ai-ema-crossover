#!/usr/bin/env python3
"""SRP AI Strategy 01: long-only NSE equity EMA crossover application.

This module is the complete application: configuration, DhanHQ integration,
indicators, risk, BACKTEST, PAPER and confirmed LIVE execution.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import signal
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

IST = ZoneInfo("Asia/Kolkata")
STRATEGY_NAME = "SRP AI Strategy 01 EMA Crossover"
NSE_EQ = "NSE_EQ"
EQUITY = "EQUITY"
ALLOWED_TIMEFRAMES = {1, 5, 15, 25, 60}
NIFTY50_URLS = (
    "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv",
    "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
)
NIFTY100_URLS = (
    "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv",
    "https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv",
)
SCRIP_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
PLACEHOLDER_CREDENTIALS = {
    "",
    "YOUR_DHAN_CLIENT_ID",
    "YOUR_DHAN_ACCESS_TOKEN",
    "changeme",
}

LOGGER = logging.getLogger("ema_crossover")
SHUTDOWN_REQUESTED = False
MIN_PYTHON = (3, 10)
PROJECT_MAIN = Path(__file__).resolve()
PID_FILE_NAME = "ema_crossover.pid"


def require_python() -> None:
    """Fail fast when the interpreter is older than the DhanHQ SDK supports."""

    if sys.version_info >= MIN_PYTHON:
        return
    current = ".".join(str(part) for part in sys.version_info[:3])
    raise SystemExit(
        "Python 3.10 or newer is required. "
        f"Current interpreter is {current} ({sys.executable}). "
        "The installed dhanhq SDK uses match/case syntax and cannot import on older Python. "
        "On Amazon Linux Lightsail install Python 3.11, recreate the virtualenv with "
        "`python3.11 -m venv .venv`, then reinstall requirements."
    )


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class Candle:
    """One OHLCV candle with an IST start timestamp."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts.isoformat(),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Candle":
        ts = datetime.fromisoformat(payload["ts"])
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        return cls(
            ts=ts.astimezone(IST),
            open=float(payload["open"]),
            high=float(payload["high"]),
            low=float(payload["low"]),
            close=float(payload["close"]),
            volume=float(payload.get("volume", 0.0)),
        )


@dataclass
class Instrument:
    """Verified NSE equity instrument resolved from Dhan master data."""

    symbol: str
    security_id: str
    exchange_segment: str
    instrument_type: str
    lot_size: int
    tick_size: float
    trading_symbol: str
    display_name: str = ""


@dataclass
class Position:
    """Open long position managed by the shared strategy engine."""

    symbol: str
    security_id: str
    quantity: int
    entry_price: float
    entry_time: str
    original_stop: float
    stop_price: float
    target_price: float
    risk_per_share: float
    atr_at_entry: float
    highest_high: float
    candles_held: int = 0
    trailing_active: bool = False
    entry_charges: float = 0.0
    protective_order_id: str | None = None
    last_processed_ts: str | None = None
    signal_ts: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Position":
        return cls(**payload)


@dataclass
class TradeRecord:
    """Completed round-trip trade used by reports and recovery."""

    symbol: str
    quantity: int
    entry_time: str
    exit_time: str
    entry_price: float
    exit_price: float
    stop_price: float
    target_price: float
    exit_reason: str
    gross_pnl: float
    charges: float
    slippage: float
    net_pnl: float


@dataclass
class PortfolioState:
    """Mutable account state shared by BACKTEST, PAPER and LIVE."""

    cash: float
    equity: float
    realized_gross: float = 0.0
    realized_net: float = 0.0
    charges_paid: float = 0.0
    slippage_paid: float = 0.0
    daily_realized_net: float = 0.0
    trades_today: int = 0
    consecutive_losses: int = 0
    session_date: str = ""
    positions: dict[str, Position] = field(default_factory=dict)
    closed_trades: list[TradeRecord] = field(default_factory=list)
    processed_signals: list[str] = field(default_factory=list)
    pending_entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    block_new_entries: bool = False
    peak_equity: float = 0.0
    max_drawdown: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "cash": self.cash,
            "equity": self.equity,
            "realized_gross": self.realized_gross,
            "realized_net": self.realized_net,
            "charges_paid": self.charges_paid,
            "slippage_paid": self.slippage_paid,
            "daily_realized_net": self.daily_realized_net,
            "trades_today": self.trades_today,
            "consecutive_losses": self.consecutive_losses,
            "session_date": self.session_date,
            "positions": {k: v.to_dict() for k, v in self.positions.items()},
            "closed_trades": [asdict(t) for t in self.closed_trades],
            "processed_signals": self.processed_signals[-500:],
            "pending_entries": self.pending_entries,
            "block_new_entries": self.block_new_entries,
            "peak_equity": self.peak_equity,
            "max_drawdown": self.max_drawdown,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PortfolioState":
        state = cls(
            cash=float(payload["cash"]),
            equity=float(payload["equity"]),
            realized_gross=float(payload.get("realized_gross", 0.0)),
            realized_net=float(payload.get("realized_net", 0.0)),
            charges_paid=float(payload.get("charges_paid", 0.0)),
            slippage_paid=float(payload.get("slippage_paid", 0.0)),
            daily_realized_net=float(payload.get("daily_realized_net", 0.0)),
            trades_today=int(payload.get("trades_today", 0)),
            consecutive_losses=int(payload.get("consecutive_losses", 0)),
            session_date=str(payload.get("session_date", "")),
            processed_signals=list(payload.get("processed_signals", [])),
            pending_entries=dict(payload.get("pending_entries", {})),
            block_new_entries=bool(payload.get("block_new_entries", False)),
            peak_equity=float(payload.get("peak_equity", payload.get("equity", 0.0))),
            max_drawdown=float(payload.get("max_drawdown", 0.0)),
        )
        state.positions = {
            key: Position.from_dict(value)
            for key, value in payload.get("positions", {}).items()
        }
        state.closed_trades = [
            TradeRecord(**item) for item in payload.get("closed_trades", [])
        ]
        return state


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


class ConfigError(ValueError):
    """Raised when .env values are missing or invalid."""


def _env(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None:
        raise ConfigError(f"Missing required environment variable: {name}")
    return value.strip()


def _env_float(name: str, default: str | None = None) -> float:
    raw = _env(name, default)
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _env_int(name: str, default: str | None = None) -> int:
    raw = _env(name, default)
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _env_bool(name: str, default: str = "NO") -> bool:
    raw = _env(name, default).upper()
    if raw in {"YES", "TRUE", "1", "Y"}:
        return True
    if raw in {"NO", "FALSE", "0", "N", ""}:
        return False
    raise ConfigError(f"{name} must be YES or NO, got {raw!r}")


def _parse_hhmm(name: str, raw: str) -> tuple[int, int]:
    try:
        hour_s, minute_s = raw.split(":")
        hour, minute = int(hour_s), int(minute_s)
    except ValueError as exc:
        raise ConfigError(f"{name} must be HH:MM, got {raw!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ConfigError(f"{name} is outside a valid clock range: {raw}")
    return hour, minute


def _parse_date(name: str, raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be YYYY-MM-DD, got {raw!r}") from exc


@dataclass
class AppConfig:
    """Validated application configuration loaded from .env."""

    trading_mode: str
    live_confirmation: str
    kill_switch: bool
    kill_switch_file: str
    validate_only: bool
    client_id: str
    access_token: str
    instrument_type: str
    exchange_segment: str
    watchlist_type: str
    stock_watchlist: list[str]
    selection_mode: str
    max_instruments_to_scan: int
    timeframe_minutes: int
    ema_fast: int
    ema_slow: int
    ema_trend: int
    atr_period: int
    atr_stop_multiplier: float
    target_r_multiple: float
    trailing_enabled: bool
    trailing_activation_r: float
    max_holding_candles: int
    candle_buffer_size: int
    timezone_name: str
    market_open: tuple[int, int]
    market_close: tuple[int, int]
    trading_start: tuple[int, int]
    trading_end: tuple[int, int]
    eod_exit: tuple[int, int]
    holidays: set[date]
    initial_capital: float
    risk_per_trade: float
    max_daily_loss_percent: float
    max_open_positions: int
    max_consecutive_losses: int
    max_trades_per_day: int
    max_order_value: float
    max_order_quantity: int
    max_strategy_exposure: float
    product_type: str
    order_type: str
    limit_offset_percent: float
    protective_order_type: str
    poll_interval_seconds: float
    status_interval_seconds: float
    max_data_age_seconds: float
    order_status_timeout_seconds: float
    order_status_poll_seconds: float
    quote_min_interval_seconds: float
    backtest_start: date
    backtest_end: date
    backtest_warmup_days: int
    slippage_percent: float
    brokerage_per_order: float
    brokerage_percent: float
    stt_sell_percent: float
    exchange_txn_percent: float
    sebi_percent: float
    stamp_duty_buy_percent: float
    gst_percent: float
    runtime_dir: str
    runtime_state_path: str
    log_file_path: str
    log_level: str
    log_max_bytes: int
    log_backup_count: int

    @property
    def credentials_present(self) -> bool:
        return (
            self.client_id not in PLACEHOLDER_CREDENTIALS
            and self.access_token not in PLACEHOLDER_CREDENTIALS
        )


def load_config(env_path: str = ".env") -> AppConfig:
    """Load .env and return a validated AppConfig."""

    load_dotenv(env_path, override=False)
    holidays_raw = _env("MARKET_HOLIDAYS", "")
    holidays: set[date] = set()
    if holidays_raw:
        for item in holidays_raw.split(","):
            item = item.strip()
            if item:
                holidays.add(_parse_date("MARKET_HOLIDAYS", item))

    watchlist = [
        symbol.strip().upper()
        for symbol in _env("STOCK_WATCHLIST", "").split(",")
        if symbol.strip()
    ]
    cfg = AppConfig(
        trading_mode=_env("TRADING_MODE", "PAPER").upper(),
        live_confirmation=_env("LIVE_TRADING_CONFIRMATION", "NO").upper(),
        kill_switch=_env_bool("KILL_SWITCH", "NO"),
        kill_switch_file=_env("KILL_SWITCH_FILE", ""),
        validate_only=_env_bool("VALIDATE_ONLY", "NO") or "--validate" in sys.argv,
        client_id=_env("DHAN_CLIENT_ID", ""),
        access_token=_env("DHAN_ACCESS_TOKEN", ""),
        instrument_type=_env("INSTRUMENT_TYPE", "EQUITY").upper(),
        exchange_segment=_env("EXCHANGE_SEGMENT", "NSE_EQ").upper(),
        watchlist_type=_env("WATCHLIST_TYPE", "CUSTOM").upper(),
        stock_watchlist=watchlist,
        selection_mode=_env("INSTRUMENT_SELECTION_MODE", "MANUAL").upper(),
        max_instruments_to_scan=_env_int("MAX_INSTRUMENTS_TO_SCAN", "20"),
        timeframe_minutes=_env_int("CANDLE_TIMEFRAME_MINUTES", "5"),
        ema_fast=_env_int("EMA_FAST", "9"),
        ema_slow=_env_int("EMA_SLOW", "21"),
        ema_trend=_env_int("EMA_TREND", "50"),
        atr_period=_env_int("ATR_PERIOD", "14"),
        atr_stop_multiplier=_env_float("ATR_STOP_MULTIPLIER", "1.5"),
        target_r_multiple=_env_float("TARGET_R_MULTIPLE", "2.0"),
        trailing_enabled=_env_bool("TRAILING_STOP_ENABLED", "YES"),
        trailing_activation_r=_env_float("TRAILING_ACTIVATION_R", "1.0"),
        max_holding_candles=_env_int("MAX_HOLDING_CANDLES", "12"),
        candle_buffer_size=_env_int("CANDLE_BUFFER_SIZE", "300"),
        timezone_name=_env("TIMEZONE", "Asia/Kolkata"),
        market_open=_parse_hhmm("MARKET_OPEN_TIME", _env("MARKET_OPEN_TIME", "09:15")),
        market_close=_parse_hhmm("MARKET_CLOSE_TIME", _env("MARKET_CLOSE_TIME", "15:30")),
        trading_start=_parse_hhmm("TRADING_START_TIME", _env("TRADING_START_TIME", "09:20")),
        trading_end=_parse_hhmm("TRADING_END_TIME", _env("TRADING_END_TIME", "15:15")),
        eod_exit=_parse_hhmm("EOD_EXIT_TIME", _env("EOD_EXIT_TIME", "15:15")),
        holidays=holidays,
        initial_capital=_env_float("INITIAL_CAPITAL", "100000"),
        risk_per_trade=_env_float("RISK_PER_TRADE", "0.5"),
        max_daily_loss_percent=_env_float("MAX_DAILY_LOSS_PERCENT", "1.0"),
        max_open_positions=_env_int("MAX_OPEN_POSITIONS", "2"),
        max_consecutive_losses=_env_int("MAX_CONSECUTIVE_LOSSES", "3"),
        max_trades_per_day=_env_int("MAX_TRADES_PER_DAY", "5"),
        max_order_value=_env_float("MAX_ORDER_VALUE", "50000"),
        max_order_quantity=_env_int("MAX_ORDER_QUANTITY", "5000"),
        max_strategy_exposure=_env_float("MAX_STRATEGY_EXPOSURE", "100000"),
        product_type=_env("PRODUCT_TYPE", "INTRADAY").upper(),
        order_type=_env("ORDER_TYPE", "LIMIT").upper(),
        limit_offset_percent=_env_float("LIMIT_OFFSET_PERCENT", "0.10"),
        protective_order_type=_env("PROTECTIVE_ORDER_TYPE", "STOP_LOSS").upper(),
        poll_interval_seconds=_env_float("POLL_INTERVAL_SECONDS", "15"),
        status_interval_seconds=_env_float("STATUS_INTERVAL_SECONDS", "10"),
        max_data_age_seconds=_env_float("MAX_DATA_AGE_SECONDS", "30"),
        order_status_timeout_seconds=_env_float("ORDER_STATUS_TIMEOUT_SECONDS", "20"),
        order_status_poll_seconds=_env_float("ORDER_STATUS_POLL_SECONDS", "1"),
        quote_min_interval_seconds=_env_float("QUOTE_MIN_INTERVAL_SECONDS", "1.05"),
        backtest_start=_parse_date("BACKTEST_START_DATE", _env("BACKTEST_START_DATE", "2026-11-01")),
        backtest_end=_parse_date("BACKTEST_END_DATE", _env("BACKTEST_END_DATE", "2026-12-30")),
        backtest_warmup_days=_env_int("BACKTEST_WARMUP_DAYS", "10"),
        slippage_percent=_env_float("SLIPPAGE_PERCENT", "0.05"),
        brokerage_per_order=_env_float("BROKERAGE_PER_ORDER", "20"),
        brokerage_percent=_env_float("BROKERAGE_PERCENT", "0.03"),
        stt_sell_percent=_env_float("STT_SELL_PERCENT", "0.025"),
        exchange_txn_percent=_env_float("EXCHANGE_TXN_PERCENT", "0.00297"),
        sebi_percent=_env_float("SEBI_PERCENT", "0.0001"),
        stamp_duty_buy_percent=_env_float("STAMP_DUTY_BUY_PERCENT", "0.003"),
        gst_percent=_env_float("GST_PERCENT", "18.0"),
        runtime_dir=_env("RUNTIME_DIR", "/tmp/ema_crossover_runtime"),
        runtime_state_path=_env(
            "RUNTIME_STATE_PATH", "/tmp/ema_crossover_runtime/state.json"
        ),
        log_file_path=_env("LOG_FILE_PATH", "/tmp/ema_crossover_runtime/ema_crossover.log"),
        log_level=_env("LOG_LEVEL", "INFO").upper(),
        log_max_bytes=_env_int("LOG_MAX_BYTES", "1048576"),
        log_backup_count=_env_int("LOG_BACKUP_COUNT", "3"),
    )
    validate_config(cfg)
    return cfg


def validate_config(cfg: AppConfig) -> None:
    """Reject unsafe or incomplete configuration before any trading work."""

    if cfg.trading_mode not in {"BACKTEST", "PAPER", "LIVE"}:
        raise ConfigError("TRADING_MODE must be BACKTEST, PAPER or LIVE")
    if cfg.instrument_type != "EQUITY":
        raise ConfigError("This application trades NSE EQUITY only")
    if cfg.exchange_segment != "NSE_EQ":
        raise ConfigError("EXCHANGE_SEGMENT must be NSE_EQ")
    if cfg.watchlist_type not in {"CUSTOM", "NIFTY50", "NIFTY100"}:
        raise ConfigError("WATCHLIST_TYPE must be CUSTOM, NIFTY50 or NIFTY100")
    if cfg.watchlist_type == "CUSTOM" and not cfg.stock_watchlist:
        raise ConfigError("STOCK_WATCHLIST is required when WATCHLIST_TYPE=CUSTOM")
    if cfg.selection_mode not in {"MANUAL", "AUTO"}:
        raise ConfigError("INSTRUMENT_SELECTION_MODE must be MANUAL or AUTO")
    if cfg.max_instruments_to_scan < 1:
        raise ConfigError("MAX_INSTRUMENTS_TO_SCAN must be >= 1")
    if cfg.timeframe_minutes not in ALLOWED_TIMEFRAMES:
        raise ConfigError("CANDLE_TIMEFRAME_MINUTES must be one of 1, 5, 15, 25, 60")
    if not (1 <= cfg.ema_fast < cfg.ema_slow < cfg.ema_trend):
        raise ConfigError("Require 1 <= EMA_FAST < EMA_SLOW < EMA_TREND")
    if cfg.atr_period < 2:
        raise ConfigError("ATR_PERIOD must be >= 2")
    if cfg.atr_stop_multiplier <= 0 or cfg.target_r_multiple <= 0:
        raise ConfigError("ATR_STOP_MULTIPLIER and TARGET_R_MULTIPLE must be > 0")
    if cfg.trailing_activation_r <= 0:
        raise ConfigError("TRAILING_ACTIVATION_R must be > 0")
    if cfg.max_holding_candles < 1:
        raise ConfigError("MAX_HOLDING_CANDLES must be >= 1")
    min_buffer = max(cfg.ema_trend, cfg.atr_period) + 20
    if cfg.candle_buffer_size < min_buffer:
        raise ConfigError(f"CANDLE_BUFFER_SIZE must be >= {min_buffer}")
    if cfg.timezone_name != "Asia/Kolkata":
        raise ConfigError("TIMEZONE must be Asia/Kolkata")
    if cfg.initial_capital <= 0:
        raise ConfigError("INITIAL_CAPITAL must be > 0")
    if not (0 < cfg.risk_per_trade <= 5):
        raise ConfigError("RISK_PER_TRADE must be in (0, 5]")
    if not (0 < cfg.max_daily_loss_percent <= 10):
        raise ConfigError("MAX_DAILY_LOSS_PERCENT must be in (0, 10]")
    if cfg.max_open_positions < 1 or cfg.max_trades_per_day < 1:
        raise ConfigError("Position and trade limits must be >= 1")
    if cfg.max_consecutive_losses < 1:
        raise ConfigError("MAX_CONSECUTIVE_LOSSES must be >= 1")
    if cfg.max_order_value <= 0 or cfg.max_strategy_exposure <= 0:
        raise ConfigError("MAX_ORDER_VALUE and MAX_STRATEGY_EXPOSURE must be > 0")
    if cfg.max_order_quantity < 1:
        raise ConfigError("MAX_ORDER_QUANTITY must be >= 1")
    if cfg.product_type not in {"INTRADAY", "CNC"}:
        raise ConfigError("PRODUCT_TYPE must be INTRADAY or CNC for NSE equity")
    if cfg.order_type not in {"LIMIT", "MARKET"}:
        raise ConfigError("ORDER_TYPE must be LIMIT or MARKET")
    if cfg.protective_order_type not in {"STOP_LOSS", "STOP_LOSS_MARKET"}:
        raise ConfigError("PROTECTIVE_ORDER_TYPE must be STOP_LOSS or STOP_LOSS_MARKET")
    if cfg.poll_interval_seconds < 1:
        raise ConfigError("POLL_INTERVAL_SECONDS must be >= 1")
    if cfg.status_interval_seconds < 1:
        raise ConfigError("STATUS_INTERVAL_SECONDS must be >= 1")
    if cfg.max_data_age_seconds <= 0:
        raise ConfigError("MAX_DATA_AGE_SECONDS must be > 0")
    if cfg.backtest_end < cfg.backtest_start:
        raise ConfigError("BACKTEST_END_DATE must be on or after BACKTEST_START_DATE")
    if cfg.trading_mode in {"PAPER", "LIVE", "BACKTEST"} and not cfg.validate_only:
        if not cfg.credentials_present:
            raise ConfigError(
                "DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN must be set to real values "
                "before BACKTEST, PAPER or LIVE. Placeholders are not accepted."
            )
    if cfg.trading_mode == "LIVE" and cfg.live_confirmation != "YES":
        raise ConfigError(
            "LIVE mode requires LIVE_TRADING_CONFIRMATION=YES. "
            "The application will not place live orders without it."
        )


def configuration_summary(cfg: AppConfig) -> str:
    """Return a credential-safe configuration summary."""

    lines = [
        f"Strategy: {STRATEGY_NAME}",
        f"Mode: {cfg.trading_mode}",
        f"Watchlist type: {cfg.watchlist_type}",
        f"Selection mode: {cfg.selection_mode}",
        f"Custom watchlist: {', '.join(cfg.stock_watchlist) or '(none)'}",
        f"Scan cap: {cfg.max_instruments_to_scan}",
        f"Timeframe: {cfg.timeframe_minutes} minute",
        f"EMA: {cfg.ema_fast}/{cfg.ema_slow}/{cfg.ema_trend}",
        f"ATR: {cfg.atr_period}  stop x{cfg.atr_stop_multiplier}  target {cfg.target_r_multiple}R",
        f"Trailing: {cfg.trailing_enabled} after {cfg.trailing_activation_r}R",
        f"Max hold candles: {cfg.max_holding_candles}",
        f"Session: {cfg.trading_start[0]:02d}:{cfg.trading_start[1]:02d}"
        f"-{cfg.eod_exit[0]:02d}:{cfg.eod_exit[1]:02d} IST",
        f"Capital: {cfg.initial_capital:.2f}  risk/trade: {cfg.risk_per_trade}% of current equity",
        f"Max open positions: {cfg.max_open_positions}  max trades/day: {cfg.max_trades_per_day}",
        f"Product/order: {cfg.product_type} / {cfg.order_type}",
        f"Status interval: {cfg.status_interval_seconds:.0f}s",
        f"Kill switch: {cfg.kill_switch}",
        f"Credentials present: {cfg.credentials_present}",
        f"Client ID: {_mask_client_id(cfg.client_id)}",
    ]
    return "\n".join(lines)


def _mask_client_id(client_id: str) -> str:
    if not client_id or client_id in PLACEHOLDER_CREDENTIALS:
        return "(not set)"
    if len(client_id) <= 4:
        return "****"
    return f"{client_id[:2]}****{client_id[-2:]}"


# ---------------------------------------------------------------------------
# Logging, time and session helpers
# ---------------------------------------------------------------------------


def setup_logging(cfg: AppConfig) -> None:
    """Configure console logging and optional bounded file logging."""

    LOGGER.handlers.clear()
    LOGGER.setLevel(getattr(logging, cfg.log_level, logging.INFO))
    formatter = logging.Formatter(
        "%(asctime)s IST %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"
    )
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    LOGGER.addHandler(console)
    if cfg.log_file_path and not cfg.validate_only:
        log_path = Path(cfg.log_file_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=cfg.log_max_bytes,
            backupCount=cfg.log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        LOGGER.addHandler(file_handler)


def now_ist() -> datetime:
    return datetime.now(tz=IST)


def combine_ist(day: date, hhmm: tuple[int, int]) -> datetime:
    return datetime(day.year, day.month, day.day, hhmm[0], hhmm[1], tzinfo=IST)


def is_weekend(day: date) -> bool:
    return day.weekday() >= 5


def is_holiday(cfg: AppConfig, day: date) -> bool:
    return day in cfg.holidays


def is_trading_day(cfg: AppConfig, day: date) -> bool:
    return not is_weekend(day) and not is_holiday(cfg, day)


def candle_end(candle: Candle, timeframe_minutes: int) -> datetime:
    return candle.ts + timedelta(minutes=timeframe_minutes)


def is_candle_complete(candle: Candle, timeframe_minutes: int, now: datetime) -> bool:
    """A candle is complete only after its end timestamp has passed."""

    return now >= candle_end(candle, timeframe_minutes)


def in_entry_window(cfg: AppConfig, ts: datetime) -> bool:
    local = ts.astimezone(IST)
    if not is_trading_day(cfg, local.date()):
        return False
    start = combine_ist(local.date(), cfg.trading_start)
    end = combine_ist(local.date(), cfg.trading_end)
    return start <= local < end


def past_eod_exit(cfg: AppConfig, ts: datetime) -> bool:
    local = ts.astimezone(IST)
    return local >= combine_ist(local.date(), cfg.eod_exit)


def market_is_live(cfg: AppConfig, now: datetime) -> bool:
    """Return True during the cash-market session on a trading day."""

    local = now.astimezone(IST)
    if not is_trading_day(cfg, local.date()):
        return False
    return combine_ist(local.date(), cfg.market_open) <= local < combine_ist(
        local.date(), cfg.market_close
    )


def next_candle_close(now: datetime, timeframe_minutes: int) -> datetime:
    """Return the next completed-candle boundary in IST."""

    local = now.astimezone(IST).replace(microsecond=0)
    step = max(int(timeframe_minutes), 1) * 60
    elapsed = local.hour * 3600 + local.minute * 60 + local.second
    next_elapsed = ((elapsed // step) + 1) * step
    day_start = local.replace(hour=0, minute=0, second=0)
    return day_start + timedelta(seconds=next_elapsed)


def next_execution_text(cfg: AppConfig, now: datetime) -> str:
    """Describe the next strategy evaluation opportunity. This is not a guaranteed fill."""

    local = now.astimezone(IST)
    if not is_trading_day(cfg, local.date()) or local < combine_ist(local.date(), cfg.trading_start):
        return "WAITING FOR MARKET OPEN"
    if past_eod_exit(cfg, local):
        return "EOD EXIT WINDOW"
    if not in_entry_window(cfg, local):
        return "OUTSIDE ENTRY WINDOW"
    nxt = next_candle_close(local, cfg.timeframe_minutes)
    return f"NEXT CANDLE CHECK {nxt.strftime('%H:%M:%S')} IST"


def color_enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def paint(text: str, code: str) -> str:
    if not color_enabled():
        return text
    return f"{code}{text}\033[0m"


def pnl_text(value: float) -> str:
    rendered = f"{value:+.2f}"
    if value > 0:
        return paint(rendered, "\033[92m")
    if value < 0:
        return paint(rendered, "\033[91m")
    return rendered


def print_status_block(
    cfg: AppConfig,
    state: PortfolioState,
    last_prices: dict[str, float],
    now: datetime,
    live_quotes: bool,
) -> None:
    """Print a compact credential-safe status block. This function never places orders."""

    mode = cfg.trading_mode
    if mode == "LIVE":
        mode_text = paint("LIVE", "\033[91m")
    elif mode == "PAPER":
        mode_text = paint("PAPER", "\033[93m")
    else:
        mode_text = paint("BACKTEST", "\033[96m")

    if live_quotes:
        market_live = market_is_live(cfg, now)
        market_text = paint("LIVE", "\033[92m") if market_live else paint("CLOSED", "\033[91m")
        next_text = next_execution_text(cfg, now)
    else:
        market_text = paint("NOT USED", "\033[96m")
        next_text = "HISTORICAL REPLAY"

    unrealized = 0.0
    lines = [
        paint("========== SRP STATUS ==========", "\033[96m"),
        f"Strategy : {STRATEGY_NAME}",
        f"Mode     : {mode_text}",
        f"Market   : {market_text}",
        f"Time     : {now.astimezone(IST).strftime('%Y-%m-%d %H:%M:%S')} IST",
        f"Next     : {next_text}",
    ]
    if not state.positions:
        lines.append("Position : NO OPEN POSITION")
    else:
        lines.append(paint("Positions:", "\033[95m"))
        for symbol, position in state.positions.items():
            ltp = last_prices.get(symbol, position.entry_price)
            upnl = (ltp - position.entry_price) * position.quantity
            unrealized += upnl
            lines.append(
                f"  {symbol} qty={position.quantity} entry={position.entry_price:.2f} "
                f"ltp={ltp:.2f} uPnL={pnl_text(upnl)} "
                f"stop={position.stop_price:.2f} target={position.target_price:.2f}"
            )
    lines.extend(
        [
            f"uPnL     : {pnl_text(unrealized)}",
            f"rPnL     : {pnl_text(state.realized_net)}",
            f"Equity   : {state.equity:.2f}",
            paint("================================", "\033[96m"),
        ]
    )
    print("\n".join(lines), flush=True)


def kill_switch_active(cfg: AppConfig) -> bool:
    if cfg.kill_switch:
        return True
    if cfg.kill_switch_file and Path(cfg.kill_switch_file).exists():
        return True
    return False


def request_shutdown(signum: int, _frame: Any) -> None:
    global SHUTDOWN_REQUESTED
    SHUTDOWN_REQUESTED = True
    LOGGER.warning("Shutdown requested by signal %s", signum)


def install_signal_handlers() -> None:
    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)


def pid_file_path(cfg: AppConfig) -> Path:
    """Return this strategy's PID file under its own runtime directory."""

    return Path(cfg.runtime_dir) / PID_FILE_NAME


def process_is_running(pid: int) -> bool:
    """Return True when a process ID is currently alive."""

    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def read_pid_payload(path: Path) -> dict[str, Any] | None:
    """Read the JSON PID payload written by this strategy."""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def acquire_pid_file(cfg: AppConfig) -> Path:
    """Claim this strategy's PID file, replacing only a stale previous run."""

    path = pid_file_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        payload = read_pid_payload(path) or {}
        try:
            existing_pid = int(payload.get("pid", 0))
        except (TypeError, ValueError):
            existing_pid = 0
        existing_main = str(payload.get("main_path", ""))
        if (
            existing_pid
            and existing_pid != os.getpid()
            and process_is_running(existing_pid)
            and existing_main == str(PROJECT_MAIN)
        ):
            raise RuntimeError(
                "This strategy is already running as PID "
                f"{existing_pid}. Stop it with `python stop.py` in {PROJECT_MAIN.parent}."
            )
    payload = {
        "pid": os.getpid(),
        "main_path": str(PROJECT_MAIN),
        "strategy": STRATEGY_NAME,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    LOGGER.info("Wrote strategy PID file %s for PID %s", path, os.getpid())
    return path


def release_pid_file(path: Path) -> None:
    """Remove the PID file only if it still belongs to this process."""

    payload = read_pid_payload(path) if path.exists() else None
    if not payload:
        return
    try:
        owner_pid = int(payload.get("pid", 0))
    except (TypeError, ValueError):
        owner_pid = 0
    if owner_pid == os.getpid():
        try:
            path.unlink()
        except OSError:
            LOGGER.warning("Could not remove PID file %s", path)


# ---------------------------------------------------------------------------
# Indicators and strategy rules
# ---------------------------------------------------------------------------


def ema_series(values: list[float], period: int) -> list[float | None]:
    """Return EMA values seeded with an SMA of the first `period` closes."""

    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    multiplier = 2.0 / (period + 1.0)
    prev = seed
    for idx in range(period, len(values)):
        prev = (values[idx] - prev) * multiplier + prev
        out[idx] = prev
    return out


def true_ranges(candles: list[Candle]) -> list[float]:
    ranges: list[float] = []
    for idx, candle in enumerate(candles):
        if idx == 0:
            ranges.append(candle.high - candle.low)
            continue
        prev_close = candles[idx - 1].close
        ranges.append(
            max(
                candle.high - candle.low,
                abs(candle.high - prev_close),
                abs(candle.low - prev_close),
            )
        )
    return ranges


def atr_series(candles: list[Candle], period: int) -> list[float | None]:
    """Wilder ATR. The first ATR is the SMA of the first `period` true ranges."""

    ranges = true_ranges(candles)
    out: list[float | None] = [None] * len(candles)
    if period <= 0 or len(ranges) < period:
        return out
    atr = sum(ranges[:period]) / period
    out[period - 1] = atr
    for idx in range(period, len(ranges)):
        atr = ((atr * (period - 1)) + ranges[idx]) / period
        out[idx] = atr
    return out


def crossed_above(prev_fast: float, prev_slow: float, fast: float, slow: float) -> bool:
    return prev_fast <= prev_slow and fast > slow


def crossed_below(prev_fast: float, prev_slow: float, fast: float, slow: float) -> bool:
    return prev_fast >= prev_slow and fast < slow


@dataclass
class IndicatorSnapshot:
    ema_fast: float
    ema_slow: float
    ema_trend: float
    atr: float
    prev_ema_fast: float
    prev_ema_slow: float


def latest_indicators(cfg: AppConfig, candles: list[Candle]) -> IndicatorSnapshot | None:
    """Compute indicators on completed candles only. Returns None until warmed up."""

    closes = [c.close for c in candles]
    fast = ema_series(closes, cfg.ema_fast)
    slow = ema_series(closes, cfg.ema_slow)
    trend = ema_series(closes, cfg.ema_trend)
    atr = atr_series(candles, cfg.atr_period)
    if len(candles) < 2:
        return None
    values = (fast[-1], slow[-1], trend[-1], atr[-1], fast[-2], slow[-2])
    if any(v is None for v in values):
        return None
    return IndicatorSnapshot(
        ema_fast=float(fast[-1]),
        ema_slow=float(slow[-1]),
        ema_trend=float(trend[-1]),
        atr=float(atr[-1]),
        prev_ema_fast=float(fast[-2]),
        prev_ema_slow=float(slow[-2]),
    )


def long_entry_signal(candle: Candle, snap: IndicatorSnapshot) -> bool:
    """EMA fast crosses above EMA slow and the completed close is above EMA trend."""

    return (
        crossed_above(snap.prev_ema_fast, snap.prev_ema_slow, snap.ema_fast, snap.ema_slow)
        and candle.close > snap.ema_trend
    )


def long_exit_cross(snap: IndicatorSnapshot) -> bool:
    return crossed_below(
        snap.prev_ema_fast, snap.prev_ema_slow, snap.ema_fast, snap.ema_slow
    )


def initial_stop(entry_price: float, atr: float, multiplier: float) -> float:
    return entry_price - (multiplier * atr)


def target_price(entry_price: float, stop: float, r_multiple: float) -> float:
    risk = entry_price - stop
    return entry_price + (r_multiple * risk)


def update_trailing_stop(
    position: Position,
    candle: Candle,
    atr: float,
    cfg: AppConfig,
) -> None:
    """Activate after +1R and trail to highest high minus ATR stop distance."""

    position.highest_high = max(position.highest_high, candle.high)
    if not cfg.trailing_enabled:
        return
    activation = position.entry_price + (
        cfg.trailing_activation_r * position.risk_per_share
    )
    if position.highest_high >= activation:
        position.trailing_active = True
    if not position.trailing_active:
        return
    trailed = position.highest_high - (cfg.atr_stop_multiplier * atr)
    if trailed > position.stop_price:
        LOGGER.info(
            "Trailing stop raised for %s from %.4f to %.4f",
            position.symbol,
            position.stop_price,
            trailed,
        )
        position.stop_price = trailed


def round_to_tick(price: float, tick_size: float) -> float:
    if tick_size <= 0:
        return round(price, 2)
    ticks = round(price / tick_size)
    return round(ticks * tick_size, 4)


# ---------------------------------------------------------------------------
# Charges, sizing and risk
# ---------------------------------------------------------------------------


def estimate_charges(cfg: AppConfig, side: str, quantity: int, price: float) -> float:
    """Estimate NSE equity intraday/delivery charges from configurable rates."""

    turnover = abs(quantity * price)
    brokerage = min(cfg.brokerage_per_order, turnover * cfg.brokerage_percent / 100.0)
    exchange = turnover * cfg.exchange_txn_percent / 100.0
    sebi = turnover * cfg.sebi_percent / 100.0
    stt = turnover * cfg.stt_sell_percent / 100.0 if side.upper() == "SELL" else 0.0
    stamp = turnover * cfg.stamp_duty_buy_percent / 100.0 if side.upper() == "BUY" else 0.0
    gst = (brokerage + exchange + sebi) * cfg.gst_percent / 100.0
    return brokerage + exchange + sebi + stt + stamp + gst


def apply_slippage(price: float, side: str, slippage_percent: float) -> float:
    bump = price * slippage_percent / 100.0
    if side.upper() == "BUY":
        return price + bump
    return price - bump


def current_exposure(state: PortfolioState) -> float:
    return sum(pos.quantity * pos.entry_price for pos in state.positions.values())


def mark_to_market(state: PortfolioState, last_prices: dict[str, float]) -> None:
    unrealized = 0.0
    invested = 0.0
    for symbol, pos in state.positions.items():
        last = last_prices.get(symbol, pos.entry_price)
        unrealized += (last - pos.entry_price) * pos.quantity
        invested += pos.entry_price * pos.quantity
    state.equity = state.cash + invested + unrealized
    state.peak_equity = max(state.peak_equity, state.equity)
    drawdown = state.peak_equity - state.equity
    state.max_drawdown = max(state.max_drawdown, drawdown)


def reset_session_counters(state: PortfolioState, session_date: str) -> None:
    if state.session_date != session_date:
        state.session_date = session_date
        state.daily_realized_net = 0.0
        state.trades_today = 0
        state.consecutive_losses = 0


def position_size(
    cfg: AppConfig,
    state: PortfolioState,
    instrument: Instrument,
    entry_price: float,
    stop_price: float,
    available_cash: float,
) -> int:
    """Size from stop distance and current-equity risk, then apply hard caps."""

    risk_per_share = entry_price - stop_price
    if risk_per_share <= 0:
        return 0
    risk_budget = state.equity * cfg.risk_per_trade / 100.0
    raw_qty = math.floor(risk_budget / risk_per_share)
    lot = max(instrument.lot_size, 1)
    qty = (raw_qty // lot) * lot
    max_by_cash = math.floor(available_cash / entry_price) if entry_price > 0 else 0
    max_by_value = math.floor(cfg.max_order_value / entry_price) if entry_price > 0 else 0
    remaining_exposure = cfg.max_strategy_exposure - current_exposure(state)
    max_by_exposure = (
        math.floor(remaining_exposure / entry_price) if entry_price > 0 else 0
    )
    qty = min(qty, max_by_cash, max_by_value, max_by_exposure, cfg.max_order_quantity)
    qty = (qty // lot) * lot
    return max(qty, 0)


def reject_new_entry_reason(
    cfg: AppConfig,
    state: PortfolioState,
    symbol: str,
    now: datetime,
    data_fresh: bool,
) -> str | None:
    if kill_switch_active(cfg) or state.block_new_entries:
        return "kill switch or protective-order recovery is blocking new entries"
    if not data_fresh:
        return "market data is stale, missing or inconsistent"
    if not in_entry_window(cfg, now):
        return "outside configured entry window"
    if past_eod_exit(cfg, now):
        return "mandatory end-of-day exit window"
    if symbol in state.positions:
        return "duplicate entry blocked; position already open"
    if len(state.positions) >= cfg.max_open_positions:
        return "maximum open positions reached"
    if state.trades_today >= cfg.max_trades_per_day:
        return "maximum trades per day reached"
    if state.consecutive_losses >= cfg.max_consecutive_losses:
        return "maximum consecutive losses reached"
    daily_limit = state.equity * cfg.max_daily_loss_percent / 100.0
    if state.daily_realized_net <= -daily_limit:
        return "maximum daily loss reached"
    return None


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def ensure_runtime_dir(cfg: AppConfig) -> None:
    Path(cfg.runtime_dir).mkdir(parents=True, exist_ok=True)
    Path(cfg.runtime_state_path).parent.mkdir(parents=True, exist_ok=True)


def save_state(cfg: AppConfig, state: PortfolioState) -> None:
    ensure_runtime_dir(cfg)
    tmp_path = Path(cfg.runtime_state_path).with_suffix(".tmp")
    tmp_path.write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")
    tmp_path.replace(cfg.runtime_state_path)
    LOGGER.info("Saved runtime state to %s", cfg.runtime_state_path)


def load_state(cfg: AppConfig) -> PortfolioState | None:
    path = Path(cfg.runtime_state_path)
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    LOGGER.info("Recovered runtime state from %s", cfg.runtime_state_path)
    return PortfolioState.from_dict(payload)


# ---------------------------------------------------------------------------
# HTTP helpers and instrument resolution
# ---------------------------------------------------------------------------


def http_get(url: str, timeout: int = 30) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 EMA-Crossover-App",
            "Accept": "text/csv,application/json,text/plain,*/*",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def download_index_constituents(watchlist_type: str) -> list[str]:
    urls = NIFTY50_URLS if watchlist_type == "NIFTY50" else NIFTY100_URLS
    last_error: Exception | None = None
    for url in urls:
        try:
            raw = http_get(url).decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(raw))
            symbols: list[str] = []
            for row in reader:
                symbol = (row.get("Symbol") or row.get("SYMBOL") or "").strip().upper()
                series = (row.get("Series") or row.get("SERIES") or "EQ").strip().upper()
                if symbol and series in {"EQ", "BE", ""}:
                    symbols.append(symbol)
            if symbols:
                LOGGER.info(
                    "Downloaded %s constituents from %s (%s symbols)",
                    watchlist_type,
                    url,
                    len(symbols),
                )
                return symbols
        except Exception as exc:  # noqa: BLE001 - fail over to the next official URL
            last_error = exc
            LOGGER.warning("Constituent download failed from %s: %s", url, exc)
    raise RuntimeError(
        f"Unable to download verified {watchlist_type} constituents. "
        f"Last error: {last_error}"
    )


def _row_get(row: dict[str, Any], *names: str) -> str:
    for name in names:
        if name in row and row[name] not in (None, ""):
            return str(row[name]).strip()
    return ""


def load_security_master_rows() -> list[dict[str, str]]:
    """Load current Dhan instrument master via SDK, with documented CSV fallback."""

    try:
        from dhanhq import dhanhq as dhan_mod

        fetch = getattr(dhan_mod, "fetch_security_list", None)
        if callable(fetch):
            cache_path = Path("/tmp/ema_crossover_runtime/security_id_list.csv")
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                frame = fetch("compact", str(cache_path))
            except TypeError:
                frame = fetch("compact")
            if frame is not None and not getattr(frame, "empty", True):
                LOGGER.info("Loaded Dhan security master through fetch_security_list")
                return [
                    {str(k): "" if v is None else str(v) for k, v in record.items()}
                    for record in frame.to_dict(orient="records")
                ]
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("SDK security-master fetch failed: %s", exc)

    LOGGER.info("Falling back to documented Dhan compact scrip-master CSV")
    raw = http_get(SCRIP_MASTER_URL).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(raw))
    return [{str(k): (v or "").strip() for k, v in row.items()} for row in reader]


def resolve_nse_equity(symbol: str, rows: list[dict[str, str]]) -> Instrument | None:
    """Resolve one NSE cash equity from verified Dhan instrument rows."""

    query = symbol.strip().upper()
    exact: list[dict[str, str]] = []
    for row in rows:
        exchange = _row_get(row, "SEM_EXM_EXCH_ID", "EXCH_ID").upper()
        instrument = _row_get(row, "SEM_INSTRUMENT_NAME", "INSTRUMENT").upper()
        trading = _row_get(row, "SEM_TRADING_SYMBOL", "SYMBOL_NAME").upper()
        series = _row_get(row, "SEM_SERIES", "SERIES").upper()
        if exchange != "NSE":
            continue
        if instrument not in {"EQUITY", "ES", ""}:
            continue
        if series and series not in {"EQ", "BE"}:
            continue
        if trading == query:
            exact.append(row)
    if not exact:
        return None
    row = exact[0]
    security_id = _row_get(row, "SEM_SMST_SECURITY_ID", "SECURITY_ID", "SEM_SECURITY_ID")
    if not security_id:
        return None
    lot_raw = _row_get(row, "SEM_LOT_UNITS", "LOT_SIZE") or "1"
    tick_raw = _row_get(row, "SEM_TICK_SIZE", "TICK_SIZE") or "0.05"
    try:
        lot_size = max(int(float(lot_raw)), 1)
    except ValueError:
        lot_size = 1
    try:
        tick_size = float(tick_raw)
    except ValueError:
        tick_size = 0.05
    # Dhan compact master stores equity tick size in paise (10.0 => Rs 0.10).
    if tick_size >= 1.0:
        tick_size = tick_size / 100.0
    return Instrument(
        symbol=query,
        security_id=str(int(float(security_id))) if security_id.replace(".", "", 1).isdigit() else security_id,
        exchange_segment=NSE_EQ,
        instrument_type=EQUITY,
        lot_size=lot_size,
        tick_size=tick_size if tick_size > 0 else 0.05,
        trading_symbol=_row_get(row, "SEM_TRADING_SYMBOL", "SYMBOL_NAME") or query,
        display_name=_row_get(row, "SEM_CUSTOM_SYMBOL", "DISPLAY_NAME"),
    )


def build_universe(cfg: AppConfig) -> list[Instrument]:
    """Build the configured universe and resolve every symbol from Dhan data."""

    if cfg.watchlist_type == "CUSTOM":
        symbols = list(cfg.stock_watchlist)
    else:
        symbols = download_index_constituents(cfg.watchlist_type)
    if cfg.selection_mode == "MANUAL" and cfg.watchlist_type == "CUSTOM":
        selected_symbols = symbols
    else:
        selected_symbols = symbols
    if len(selected_symbols) > cfg.max_instruments_to_scan:
        LOGGER.warning(
            "Universe has %s symbols; scanning only the first %s because of "
            "MAX_INSTRUMENTS_TO_SCAN. Increase the cap to scan more names.",
            len(selected_symbols),
            cfg.max_instruments_to_scan,
        )
        selected_symbols = selected_symbols[: cfg.max_instruments_to_scan]

    rows = load_security_master_rows()
    resolved: list[Instrument] = []
    for symbol in selected_symbols:
        instrument = resolve_nse_equity(symbol, rows)
        if instrument is None:
            LOGGER.error("Skipping unresolved or non-NSE-equity symbol: %s", symbol)
            continue
        resolved.append(instrument)
        LOGGER.info(
            "Resolved %s -> security_id=%s lot=%s tick=%s",
            instrument.symbol,
            instrument.security_id,
            instrument.lot_size,
            instrument.tick_size,
        )
    if not resolved:
        raise RuntimeError("No instruments could be resolved from verified Dhan data")
    if cfg.selection_mode == "AUTO":
        LOGGER.info(
            "AUTO selection kept %s verified instruments from the configured universe",
            len(resolved),
        )
    print("Selected instruments:")
    for instrument in resolved:
        print(
            f"  {instrument.symbol}  id={instrument.security_id}  "
            f"lot={instrument.lot_size}  tick={instrument.tick_size}"
        )
    return resolved


# ---------------------------------------------------------------------------
# Dhan gateway
# ---------------------------------------------------------------------------


def unwrap_sdk(response: Any) -> Any:
    if isinstance(response, dict) and "status" in response:
        if response.get("status") != "success":
            raise RuntimeError(f"Dhan SDK failure: {response.get('remarks')}")
        return response.get("data")
    return response


def first_callable(obj: Any, names: Iterable[str]) -> Callable[..., Any]:
    for name in names:
        method = getattr(obj, name, None)
        if callable(method):
            return method
    raise RuntimeError(f"Installed Dhan SDK is missing methods: {list(names)}")


class DhanGateway:
    """Thin wrapper around documented DhanHQ SDK methods."""

    def __init__(self, cfg: AppConfig) -> None:
        from dhanhq import DhanContext, dhanhq

        self.cfg = cfg
        self.context = DhanContext(cfg.client_id, cfg.access_token)
        self.client = dhanhq(self.context)
        self._last_quote_ts = 0.0

    def verify_connectivity(self) -> dict[str, Any]:
        profile: dict[str, Any] = {}
        try:
            from dhanhq import DhanLogin

            login = DhanLogin(self.cfg.client_id)
            profile_fn = getattr(login, "user_profile", None)
            if callable(profile_fn):
                raw = profile_fn(self.cfg.access_token)
                data = unwrap_sdk(raw) if isinstance(raw, dict) else raw
                if isinstance(data, dict):
                    profile = data
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Profile check was unavailable: %s", exc)
        funds = self.get_funds()
        LOGGER.info(
            "Dhan connectivity verified. dataPlan=%s tokenValidity=%s",
            profile.get("dataPlan", "unknown"),
            profile.get("tokenValidity", "unknown"),
        )
        return {"profile": profile, "funds": funds}

    def get_funds(self) -> dict[str, Any]:
        data = unwrap_sdk(self.client.get_fund_limits())
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected fund-limit payload")
        return data

    def available_balance(self) -> float:
        funds = self.get_funds()
        raw = funds.get("availabelBalance", funds.get("availableBalance", 0.0))
        return float(raw or 0.0)

    def get_positions(self) -> list[dict[str, Any]]:
        data = unwrap_sdk(self.client.get_positions())
        return list(data or [])

    def get_orders(self) -> list[dict[str, Any]]:
        data = unwrap_sdk(self.client.get_order_list())
        return list(data or [])

    def get_trades(self) -> list[dict[str, Any]]:
        data = unwrap_sdk(self.client.get_trade_book())
        return list(data or [])

    def get_order(self, order_id: str) -> dict[str, Any]:
        data = unwrap_sdk(self.client.get_order_by_id(order_id))
        if isinstance(data, list) and data:
            return dict(data[0])
        if isinstance(data, dict):
            return data
        raise RuntimeError(f"Unexpected order payload for {order_id}")

    def get_order_by_correlation(self, correlation_id: str) -> dict[str, Any] | None:
        method = None
        for name in (
            "get_order_by_correlationID",
            "get_order_by_corelation_id",
            "get_order_by_correlation_id",
        ):
            candidate = getattr(self.client, name, None)
            if callable(candidate):
                method = candidate
                break
        if method is None:
            return None
        try:
            data = unwrap_sdk(method(correlation_id))
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Correlation lookup failed for %s: %s", correlation_id, exc)
            return None
        if isinstance(data, list) and data:
            return dict(data[0])
        if isinstance(data, dict):
            return data
        return None

    def historical_intraday(
        self,
        instrument: Instrument,
        from_date: str,
        to_date: str,
    ) -> list[Candle]:
        method = first_callable(
            self.client, ("intraday_minute_data", "get_intraday_data")
        )
        interval_value: int | str = self.cfg.timeframe_minutes
        try:
            response = method(
                security_id=instrument.security_id,
                exchange_segment=instrument.exchange_segment,
                instrument_type=instrument.instrument_type,
                from_date=from_date,
                to_date=to_date,
                interval=interval_value,
                oi=False,
            )
        except TypeError:
            try:
                response = method(
                    security_id=instrument.security_id,
                    exchange_segment=instrument.exchange_segment,
                    instrument_type=instrument.instrument_type,
                    from_date=from_date,
                    to_date=to_date,
                    interval=str(self.cfg.timeframe_minutes),
                )
            except TypeError:
                response = method(
                    instrument.security_id,
                    instrument.exchange_segment,
                    instrument.instrument_type,
                    from_date,
                    to_date,
                    self.cfg.timeframe_minutes,
                )
        data = unwrap_sdk(response)
        return candles_from_sdk_payload(self.client, data)

    def quote_snapshot(self, instruments: list[Instrument]) -> dict[str, dict[str, Any]]:
        elapsed = time.time() - self._last_quote_ts
        wait_for = self.cfg.quote_min_interval_seconds - elapsed
        if wait_for > 0:
            time.sleep(wait_for)
        securities = {NSE_EQ: [int(item.security_id) for item in instruments]}
        method = None
        for name in ("quote_data", "ohlc_data", "ticker_data"):
            candidate = getattr(self.client, name, None)
            if callable(candidate):
                method = candidate
                break
        if method is None:
            raise RuntimeError("Installed Dhan SDK has no documented quote method")
        raw = unwrap_sdk(method(securities))
        self._last_quote_ts = time.time()
        payload = raw.get(NSE_EQ, raw) if isinstance(raw, dict) else {}
        result: dict[str, dict[str, Any]] = {}
        by_id = {item.security_id: item.symbol for item in instruments}
        if isinstance(payload, dict):
            for security_id, quote in payload.items():
                symbol = by_id.get(str(security_id), str(security_id))
                result[symbol] = quote if isinstance(quote, dict) else {"last_price": quote}
        return result

    def margin_required(
        self, instrument: Instrument, quantity: int, price: float, side: str
    ) -> dict[str, Any]:
        method = first_callable(
            self.client, ("margin_calculator", "get_margin_calculator")
        )
        try:
            response = method(
                security_id=instrument.security_id,
                exchange_segment=instrument.exchange_segment,
                transaction_type=side,
                quantity=quantity,
                product_type=self.cfg.product_type,
                price=price,
                trigger_price=0,
            )
        except TypeError:
            response = method(
                instrument.security_id,
                instrument.exchange_segment,
                side,
                quantity,
                self.cfg.product_type,
                price,
            )
        data = unwrap_sdk(response)
        return data if isinstance(data, dict) else {}

    def place_order(self, **kwargs: Any) -> dict[str, Any]:
        if self.cfg.trading_mode != "LIVE":
            raise RuntimeError("Broker order placement is blocked outside LIVE mode")
        LOGGER.info("LIVE order request: %s", {k: v for k, v in kwargs.items() if k != "tag"})
        response = self.client.place_order(**kwargs)
        LOGGER.info("LIVE order response status=%s", response.get("status") if isinstance(response, dict) else "n/a")
        data = unwrap_sdk(response)
        return data if isinstance(data, dict) else {"raw": data}

    def modify_order(self, **kwargs: Any) -> dict[str, Any]:
        if self.cfg.trading_mode != "LIVE":
            raise RuntimeError("Broker order modification is blocked outside LIVE mode")
        data = unwrap_sdk(self.client.modify_order(**kwargs))
        return data if isinstance(data, dict) else {"raw": data}

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        if self.cfg.trading_mode != "LIVE":
            raise RuntimeError("Broker order cancellation is blocked outside LIVE mode")
        try:
            response = self.client.cancel_order(order_id=order_id)
        except TypeError:
            response = self.client.cancel_order(order_id)
        data = unwrap_sdk(response)
        return data if isinstance(data, dict) else {"raw": data}


def candles_from_sdk_payload(client: Any, data: Any) -> list[Candle]:
    if not isinstance(data, dict):
        raise RuntimeError("Historical payload is not a dictionary")
    timestamps = data.get("timestamp") or data.get("start_Time") or []
    opens = data.get("open") or []
    highs = data.get("high") or []
    lows = data.get("low") or []
    closes = data.get("close") or []
    volumes = data.get("volume") or [0] * len(timestamps)
    candles: list[Candle] = []
    convert = getattr(client, "convert_to_date_time", None)
    for idx, raw_ts in enumerate(timestamps):
        ts = _coerce_timestamp(raw_ts, convert)
        candle = Candle(
            ts=ts,
            open=float(opens[idx]),
            high=float(highs[idx]),
            low=float(lows[idx]),
            close=float(closes[idx]),
            volume=float(volumes[idx] if idx < len(volumes) else 0.0),
        )
        if candle.high < candle.low or min(candle.open, candle.close, candle.high, candle.low) <= 0:
            LOGGER.warning("Dropping invalid candle at %s", ts.isoformat())
            continue
        candles.append(candle)
    candles.sort(key=lambda item: item.ts)
    deduped: list[Candle] = []
    seen: set[datetime] = set()
    for candle in candles:
        if candle.ts in seen:
            continue
        seen.add(candle.ts)
        deduped.append(candle)
    return deduped


def _coerce_timestamp(raw_ts: Any, convert: Callable[..., Any] | None) -> datetime:
    if isinstance(raw_ts, datetime):
        ts = raw_ts
    elif isinstance(raw_ts, (int, float)):
        ts = datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
    elif isinstance(raw_ts, str) and raw_ts.isdigit():
        ts = datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
    elif callable(convert):
        converted = convert(raw_ts)
        ts = converted if isinstance(converted, datetime) else datetime.fromisoformat(str(converted))
    else:
        ts = datetime.fromisoformat(str(raw_ts))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=IST)
    return ts.astimezone(IST)


def fetch_history_range(
    gateway: DhanGateway,
    instrument: Instrument,
    start: date,
    end: date,
) -> list[Candle]:
    """Fetch intraday history in documented 90-day chunks."""

    candles: list[Candle] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=89), end)
        from_str = cursor.isoformat()
        to_str = (chunk_end + timedelta(days=1)).isoformat()
        LOGGER.info(
            "Fetching %s history %s to %s", instrument.symbol, from_str, chunk_end.isoformat()
        )
        chunk = gateway.historical_intraday(instrument, from_str, to_str)
        candles.extend(chunk)
        cursor = chunk_end + timedelta(days=1)
        time.sleep(0.25)
    candles.sort(key=lambda item: item.ts)
    unique: list[Candle] = []
    seen: set[datetime] = set()
    for candle in candles:
        if candle.ts in seen:
            continue
        seen.add(candle.ts)
        unique.append(candle)
    return unique


def completed_only(
    candles: list[Candle], timeframe_minutes: int, now: datetime
) -> list[Candle]:
    return [c for c in candles if is_candle_complete(c, timeframe_minutes, now)]


def data_is_fresh(candles: list[Candle], cfg: AppConfig, now: datetime) -> bool:
    if not candles:
        return False
    last_end = candle_end(candles[-1], cfg.timeframe_minutes)
    age = (now - last_end).total_seconds()
    if age > max(cfg.max_data_age_seconds, cfg.timeframe_minutes * 60 + 60):
        # During a live session the last completed candle can be up to one
        # timeframe old; MAX_DATA_AGE_SECONDS still applies to quote freshness.
        if in_entry_window(cfg, now) or (
            is_trading_day(cfg, now.date())
            and combine_ist(now.date(), cfg.market_open)
            <= now
            <= combine_ist(now.date(), cfg.market_close)
        ):
            return age <= (cfg.timeframe_minutes * 60 + cfg.max_data_age_seconds)
    return True


# ---------------------------------------------------------------------------
# Shared execution helpers
# ---------------------------------------------------------------------------


def new_state(cfg: AppConfig) -> PortfolioState:
    return PortfolioState(
        cash=cfg.initial_capital,
        equity=cfg.initial_capital,
        peak_equity=cfg.initial_capital,
        session_date=now_ist().date().isoformat(),
    )


def signal_key(symbol: str, candle: Candle, kind: str) -> str:
    return f"{symbol}|{candle.ts.isoformat()}|{kind}"


def remember_signal(state: PortfolioState, key: str) -> bool:
    if key in state.processed_signals:
        return False
    state.processed_signals.append(key)
    return True


def open_long(
    cfg: AppConfig,
    state: PortfolioState,
    instrument: Instrument,
    fill_price: float,
    quantity: int,
    stop: float,
    target: float,
    atr: float,
    when: datetime,
    signal_ts: str,
    charges: float,
    slippage_cost: float,
) -> Position:
    position = Position(
        symbol=instrument.symbol,
        security_id=instrument.security_id,
        quantity=quantity,
        entry_price=fill_price,
        entry_time=when.isoformat(),
        original_stop=stop,
        stop_price=stop,
        target_price=target,
        risk_per_share=fill_price - stop,
        atr_at_entry=atr,
        highest_high=fill_price,
        entry_charges=charges,
        signal_ts=signal_ts,
    )
    state.positions[instrument.symbol] = position
    state.cash -= fill_price * quantity + charges
    state.charges_paid += charges
    state.slippage_paid += slippage_cost
    state.trades_today += 1
    LOGGER.info(
        "Opened LONG %s qty=%s price=%.4f stop=%.4f target=%.4f charges=%.2f",
        instrument.symbol,
        quantity,
        fill_price,
        stop,
        target,
        charges,
    )
    return position


def close_long(
    cfg: AppConfig,
    state: PortfolioState,
    position: Position,
    fill_price: float,
    when: datetime,
    reason: str,
    charges: float,
    slippage_cost: float,
) -> TradeRecord:
    gross = (fill_price - position.entry_price) * position.quantity
    total_charges = position.entry_charges + charges
    net = gross - total_charges
    state.cash += fill_price * position.quantity - charges
    state.charges_paid += charges
    state.slippage_paid += slippage_cost
    state.realized_gross += gross
    state.realized_net += net
    state.daily_realized_net += net
    if net < 0:
        state.consecutive_losses += 1
    else:
        state.consecutive_losses = 0
    trade = TradeRecord(
        symbol=position.symbol,
        quantity=position.quantity,
        entry_time=position.entry_time,
        exit_time=when.isoformat(),
        entry_price=position.entry_price,
        exit_price=fill_price,
        stop_price=position.stop_price,
        target_price=position.target_price,
        exit_reason=reason,
        gross_pnl=gross,
        charges=total_charges,
        slippage=slippage_cost,
        net_pnl=net,
    )
    state.closed_trades.append(trade)
    del state.positions[position.symbol]
    LOGGER.info(
        "Closed %s qty=%s price=%.4f reason=%s gross=%.2f net=%.2f",
        position.symbol,
        position.quantity,
        fill_price,
        reason,
        gross,
        net,
    )
    return trade


def evaluate_intrabar_exit(position: Position, candle: Candle) -> tuple[str, float] | None:
    """Conservative OHLC exit: stop is assumed to fill first if both are touched."""

    stop_hit = candle.low <= position.stop_price
    target_hit = candle.high >= position.target_price
    if stop_hit and target_hit:
        fill = min(candle.open, position.stop_price)
        return "STOP_LOSS", fill
    if stop_hit:
        fill = candle.open if candle.open < position.stop_price else position.stop_price
        return "STOP_LOSS", fill
    if target_hit:
        fill = candle.open if candle.open > position.target_price else position.target_price
        return "TARGET", fill
    return None


def manage_open_position_on_candle(
    cfg: AppConfig,
    state: PortfolioState,
    instrument: Instrument,
    candles: list[Candle],
    candle: Candle,
    fill_model: str,
) -> None:
    position = state.positions.get(instrument.symbol)
    if position is None:
        return
    if position.last_processed_ts == candle.ts.isoformat():
        return
    snap = latest_indicators(cfg, candles)
    if snap is None:
        return

    update_trailing_stop(position, candle, snap.atr, cfg)
    position.candles_held += 1
    position.last_processed_ts = candle.ts.isoformat()

    exit_info = evaluate_intrabar_exit(position, candle)
    reason = None
    raw_price = candle.close
    if exit_info:
        reason, raw_price = exit_info
    elif long_exit_cross(snap):
        reason, raw_price = "OPPOSITE_CROSS", candle.close
    elif position.candles_held >= cfg.max_holding_candles:
        reason, raw_price = "MAX_HOLD", candle.close
    elif past_eod_exit(cfg, candle_end(candle, cfg.timeframe_minutes)):
        reason, raw_price = "EOD_EXIT", candle.close

    if reason is None:
        return
    slipped = apply_slippage(raw_price, "SELL", cfg.slippage_percent)
    fill = round_to_tick(slipped, instrument.tick_size)
    charges = estimate_charges(cfg, "SELL", position.quantity, fill)
    close_long(
        cfg,
        state,
        position,
        fill,
        candle_end(candle, cfg.timeframe_minutes),
        reason,
        charges,
        abs(fill - raw_price) * position.quantity,
    )


def maybe_queue_or_enter(
    cfg: AppConfig,
    state: PortfolioState,
    instrument: Instrument,
    candles: list[Candle],
    candle: Candle,
    now: datetime,
    available_cash: float,
    enter_immediately: bool,
    entry_price_hint: float | None = None,
) -> None:
    snap = latest_indicators(cfg, candles)
    if snap is None:
        return
    LOGGER.debug(
        "%s indicators ema_fast=%.4f ema_slow=%.4f ema_trend=%.4f atr=%.4f",
        instrument.symbol,
        snap.ema_fast,
        snap.ema_slow,
        snap.ema_trend,
        snap.atr,
    )
    if not long_entry_signal(candle, snap):
        return
    key = signal_key(instrument.symbol, candle, "ENTRY")
    if not remember_signal(state, key):
        LOGGER.info("Duplicate entry signal ignored for %s at %s", instrument.symbol, candle.ts)
        return
    LOGGER.info("Long entry signal for %s on completed candle %s", instrument.symbol, candle.ts)
    reason = reject_new_entry_reason(cfg, state, instrument.symbol, now, True)
    if reason:
        LOGGER.info("Entry rejected for %s: %s", instrument.symbol, reason)
        return
    stop = initial_stop(candle.close, snap.atr, cfg.atr_stop_multiplier)
    if stop <= 0 or stop >= candle.close:
        LOGGER.info("Entry rejected for %s: invalid ATR stop", instrument.symbol)
        return
    if not enter_immediately:
        state.pending_entries[instrument.symbol] = {
            "signal_ts": candle.ts.isoformat(),
            "atr": snap.atr,
            "stop_ref": stop,
        }
        return
    price = entry_price_hint if entry_price_hint is not None else candle.close
    execute_simulated_entry(
        cfg, state, instrument, price, snap.atr, now, key, available_cash
    )


def execute_simulated_entry(
    cfg: AppConfig,
    state: PortfolioState,
    instrument: Instrument,
    raw_price: float,
    atr: float,
    when: datetime,
    signal_ts: str,
    available_cash: float,
) -> None:
    slipped = apply_slippage(raw_price, "BUY", cfg.slippage_percent)
    fill = round_to_tick(slipped, instrument.tick_size)
    stop = round_to_tick(initial_stop(fill, atr, cfg.atr_stop_multiplier), instrument.tick_size)
    target = round_to_tick(
        target_price(fill, stop, cfg.target_r_multiple), instrument.tick_size
    )
    qty = position_size(cfg, state, instrument, fill, stop, available_cash)
    if qty < max(instrument.lot_size, 1):
        LOGGER.info("Entry rejected for %s: quantity %s below minimum", instrument.symbol, qty)
        return
    charges = estimate_charges(cfg, "BUY", qty, fill)
    if fill * qty + charges > available_cash:
        LOGGER.info("Entry rejected for %s: insufficient simulated cash", instrument.symbol)
        return
    open_long(
        cfg,
        state,
        instrument,
        fill,
        qty,
        stop,
        target,
        atr,
        when,
        signal_ts,
        charges,
        abs(fill - raw_price) * qty,
    )


def flatten_all_simulated(
    cfg: AppConfig,
    state: PortfolioState,
    instruments: dict[str, Instrument],
    last_prices: dict[str, float],
    when: datetime,
    reason: str,
) -> None:
    for symbol in list(state.positions):
        position = state.positions[symbol]
        instrument = instruments[symbol]
        raw = last_prices.get(symbol, position.entry_price)
        fill = round_to_tick(
            apply_slippage(raw, "SELL", cfg.slippage_percent), instrument.tick_size
        )
        charges = estimate_charges(cfg, "SELL", position.quantity, fill)
        close_long(
            cfg,
            state,
            position,
            fill,
            when,
            reason,
            charges,
            abs(fill - raw) * position.quantity,
        )


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def performance_report(cfg: AppConfig, state: PortfolioState) -> str:
    trades = state.closed_trades
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]
    gross_profit = sum(t.gross_pnl for t in trades if t.gross_pnl > 0)
    gross_loss = abs(sum(t.gross_pnl for t in trades if t.gross_pnl < 0))
    win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0
    avg_profit = (sum(t.net_pnl for t in wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(t.net_pnl for t in losses) / len(losses)) if losses else 0.0
    profit_factor = (gross_profit / gross_loss) if gross_loss else (math.inf if gross_profit else 0.0)
    avg_r = 0.0
    if trades:
        ratios = []
        for trade in trades:
            risk = abs(trade.entry_price - trade.stop_price) * trade.quantity
            if risk:
                ratios.append(trade.gross_pnl / risk)
        avg_r = sum(ratios) / len(ratios) if ratios else 0.0
    max_consec = 0
    streak = 0
    for trade in trades:
        if trade.net_pnl <= 0:
            streak += 1
            max_consec = max(max_consec, streak)
        else:
            streak = 0
    lines = [
        "===== PERFORMANCE REPORT =====",
        f"Mode: {cfg.trading_mode}",
        f"Initial capital: {cfg.initial_capital:.2f}",
        f"Final capital: {state.equity:.2f}",
        f"Total trades: {len(trades)}",
        f"Winning trades: {len(wins)}",
        f"Losing trades: {len(losses)}",
        f"Win rate: {win_rate:.2f}%",
        f"Gross profit: {gross_profit:.2f}",
        f"Gross loss: {gross_loss:.2f}",
        f"Gross P&L: {state.realized_gross:.2f}",
        f"Trading charges: {state.charges_paid:.2f}",
        f"Net P&L: {state.realized_net:.2f}",
        f"Maximum drawdown: {state.max_drawdown:.2f}",
        f"Profit factor: {profit_factor:.4f}" if math.isfinite(profit_factor) else "Profit factor: inf",
        f"Average profit: {avg_profit:.2f}",
        f"Average loss: {avg_loss:.2f}",
        f"Risk-reward ratio (avg R): {avg_r:.4f}",
        f"Maximum consecutive losses: {max_consec}",
        f"Total trading costs: {state.charges_paid + state.slippage_paid:.2f}",
        f"Estimated charges are not contract-note charges.",
        "==============================",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# BACKTEST
# ---------------------------------------------------------------------------


def run_backtest(cfg: AppConfig, gateway: DhanGateway, instruments: list[Instrument]) -> None:
    """Replay genuine Dhan historical candles with next-bar entries."""

    LOGGER.info("Starting BACKTEST. Broker order methods are disabled.")
    state = new_state(cfg)
    print_status_block(cfg, state, {}, now_ist(), live_quotes=False)
    instrument_map = {item.symbol: item for item in instruments}
    history: dict[str, list[Candle]] = {}
    warmup_start = cfg.backtest_start - timedelta(days=cfg.backtest_warmup_days)
    for instrument in instruments:
        history[instrument.symbol] = fetch_history_range(
            gateway, instrument, warmup_start, cfg.backtest_end
        )
        if not history[instrument.symbol]:
            raise RuntimeError(
                f"No genuine historical candles returned for {instrument.symbol}. "
                "Backtest aborted; data was not fabricated."
            )

    all_times = sorted(
        {
            candle.ts
            for candles in history.values()
            for candle in candles
            if cfg.backtest_start <= candle.ts.date() <= cfg.backtest_end
        }
    )
    buffers: dict[str, list[Candle]] = {item.symbol: [] for item in instruments}

    # Seed warmup candles that occur before the official start date.
    for instrument in instruments:
        for candle in history[instrument.symbol]:
            if candle.ts.date() < cfg.backtest_start:
                buffers[instrument.symbol].append(candle)
                buffers[instrument.symbol] = buffers[instrument.symbol][-cfg.candle_buffer_size :]

    for ts in all_times:
        if SHUTDOWN_REQUESTED:
            break
        session = ts.date().isoformat()
        reset_session_counters(state, session)
        last_prices: dict[str, float] = {}
        for instrument in instruments:
            candle = next((c for c in history[instrument.symbol] if c.ts == ts), None)
            if candle is None:
                continue
            last_prices[instrument.symbol] = candle.close
            buf = buffers[instrument.symbol]
            buf.append(candle)
            buffers[instrument.symbol] = buf[-cfg.candle_buffer_size :]
            buf = buffers[instrument.symbol]

            pending = state.pending_entries.pop(instrument.symbol, None)
            if pending and instrument.symbol not in state.positions:
                execute_simulated_entry(
                    cfg,
                    state,
                    instrument,
                    candle.open,
                    float(pending["atr"]),
                    candle.ts,
                    str(pending["signal_ts"]),
                    state.cash,
                )

            manage_open_position_on_candle(
                cfg, state, instrument, buf, candle, fill_model="BACKTEST"
            )
            now = candle_end(candle, cfg.timeframe_minutes)
            maybe_queue_or_enter(
                cfg,
                state,
                instrument,
                buf,
                candle,
                now,
                state.cash,
                enter_immediately=False,
            )
            if past_eod_exit(cfg, now) and instrument.symbol in state.positions:
                flatten_all_simulated(
                    cfg,
                    state,
                    instrument_map,
                    last_prices,
                    now,
                    "EOD_EXIT",
                )
        mark_to_market(state, last_prices)

    last_prices = {
        symbol: candles[-1].close for symbol, candles in history.items() if candles
    }
    flatten_all_simulated(
        cfg, state, instrument_map, last_prices, now_ist(), "BACKTEST_END"
    )
    mark_to_market(state, last_prices)
    print_status_block(cfg, state, last_prices, now_ist(), live_quotes=False)
    report = performance_report(cfg, state)
    print(report)
    LOGGER.info("BACKTEST finished with %s closed trades", len(state.closed_trades))
    ensure_runtime_dir(cfg)
    report_path = Path(cfg.runtime_dir) / "backtest_report.txt"
    report_path.write_text(report + "\n", encoding="utf-8")
    trades_path = Path(cfg.runtime_dir) / "backtest_trades.json"
    trades_path.write_text(
        json.dumps([asdict(t) for t in state.closed_trades], indent=2), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# PAPER and LIVE loops
# ---------------------------------------------------------------------------


def confirm_live_startup(cfg: AppConfig, instruments: list[Instrument]) -> None:
    print("LIVE MODE REQUESTED")
    print(f"Strategy: {STRATEGY_NAME}")
    print(f"Account client: {_mask_client_id(cfg.client_id)}")
    print(f"Product: {cfg.product_type}  Order type: {cfg.order_type}")
    print(
        f"Risk/trade {cfg.risk_per_trade}% of current equity; "
        f"daily loss cap {cfg.max_daily_loss_percent}%"
    )
    print("Instruments:")
    for instrument in instruments:
        print(f"  {instrument.symbol} ({instrument.security_id})")
    print("Live trading involves financial risk, including the loss of capital.")
    if not sys.stdin.isatty():
        raise RuntimeError(
            "LIVE mode requires an interactive terminal confirmation. "
            "Refusing to start LIVE without a TTY."
        )
    typed = input("Type LIVE to enable real order placement: ").strip()
    if typed != "LIVE":
        raise RuntimeError("LIVE confirmation was not provided. No orders will be placed.")


def reconcile_live_startup(
    cfg: AppConfig,
    gateway: DhanGateway,
    state: PortfolioState,
    instruments: list[Instrument],
) -> None:
    LOGGER.info("Starting LIVE reconciliation against broker positions and orders")
    broker_positions = gateway.get_positions()
    broker_orders = gateway.get_orders()
    by_id = {item.security_id: item for item in instruments}
    open_broker = [
        pos
        for pos in broker_positions
        if int(float(pos.get("netQty") or 0)) != 0
        and str(pos.get("securityId") or pos.get("security_id") or "") in by_id
    ]
    for pos in open_broker:
        security_id = str(pos.get("securityId") or pos.get("security_id"))
        instrument = by_id[security_id]
        qty = abs(int(float(pos.get("netQty") or 0)))
        avg = float(pos.get("buyAvg") or pos.get("costPrice") or 0.0)
        existing = state.positions.get(instrument.symbol)
        if existing is None:
            LOGGER.warning(
                "Broker has an open position in %s that local state does not. "
                "Adopting broker quantity %s at average %.4f and blocking new entries "
                "until protective exits are verified.",
                instrument.symbol,
                qty,
                avg,
            )
            stop = avg * 0.99
            state.positions[instrument.symbol] = Position(
                symbol=instrument.symbol,
                security_id=instrument.security_id,
                quantity=qty,
                entry_price=avg or 0.0,
                entry_time=now_ist().isoformat(),
                original_stop=stop,
                stop_price=stop,
                target_price=avg * 1.02 if avg else 0.0,
                risk_per_share=max(avg - stop, 0.01),
                atr_at_entry=0.0,
                highest_high=avg,
            )
            state.block_new_entries = True
        elif existing.quantity != qty:
            LOGGER.warning(
                "Quantity mismatch for %s: local=%s broker=%s. Using broker quantity.",
                instrument.symbol,
                existing.quantity,
                qty,
            )
            existing.quantity = qty
    pending = [
        order
        for order in broker_orders
        if str(order.get("orderStatus", "")).upper() in {"PENDING", "TRANSIT", "PART_TRADED"}
    ]
    if pending:
        LOGGER.warning("Open broker orders at startup: %s", len(pending))
    LOGGER.info("LIVE reconciliation complete")


def live_limit_price(cfg: AppConfig, instrument: Instrument, side: str, ltp: float) -> float:
    offset = cfg.limit_offset_percent / 100.0
    raw = ltp * (1.0 + offset) if side == "BUY" else ltp * (1.0 - offset)
    return round_to_tick(raw, instrument.tick_size)


def wait_for_fill(
    cfg: AppConfig, gateway: DhanGateway, order_id: str, correlation_id: str
) -> dict[str, Any]:
    deadline = time.time() + cfg.order_status_timeout_seconds
    last: dict[str, Any] = {}
    while time.time() < deadline and not SHUTDOWN_REQUESTED:
        try:
            last = gateway.get_order(order_id)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Order status poll failed: %s", exc)
            recovered = gateway.get_order_by_correlation(correlation_id)
            if recovered:
                last = recovered
        status = str(last.get("orderStatus") or last.get("status") or "").upper()
        if status in {"TRADED", "REJECTED", "CANCELLED", "EXPIRED"}:
            return last
        time.sleep(cfg.order_status_poll_seconds)
    LOGGER.warning(
        "Order %s status uncertain after timeout. Reconciling order book before any retry.",
        order_id,
    )
    recovered = gateway.get_order_by_correlation(correlation_id)
    if recovered:
        return recovered
    for order in gateway.get_orders():
        if str(order.get("orderId")) == str(order_id):
            return order
    return last


def filled_quantity(order: dict[str, Any]) -> int:
    for key in ("filledQty", "filled_qty", "tradedQuantity", "quantity"):
        if key in order and order[key] not in (None, ""):
            try:
                value = int(float(order[key]))
            except (TypeError, ValueError):
                continue
            if key == "quantity" and str(order.get("orderStatus", "")).upper() != "TRADED":
                continue
            return value
    return 0


def average_price(order: dict[str, Any], fallback: float) -> float:
    for key in ("averageTradedPrice", "tradedPrice", "price"):
        if key in order and order[key] not in (None, "", 0, "0"):
            try:
                return float(order[key])
            except (TypeError, ValueError):
                continue
    return fallback


def place_live_entry(
    cfg: AppConfig,
    gateway: DhanGateway,
    state: PortfolioState,
    instrument: Instrument,
    ltp: float,
    atr: float,
    signal_ts: str,
) -> None:
    price = live_limit_price(cfg, instrument, "BUY", ltp) if cfg.order_type == "LIMIT" else 0.0
    ref_price = price or ltp
    stop = initial_stop(ref_price, atr, cfg.atr_stop_multiplier)
    qty = position_size(
        cfg, state, instrument, ref_price, stop, gateway.available_balance()
    )
    if qty < max(instrument.lot_size, 1):
        LOGGER.info("LIVE entry rejected for %s: quantity %s", instrument.symbol, qty)
        return
    try:
        margin = gateway.margin_required(instrument, qty, ref_price, "BUY")
        required = float(margin.get("totalMargin") or ref_price * qty)
        if gateway.available_balance() < required:
            LOGGER.info("LIVE entry rejected for %s: insufficient funds/margin", instrument.symbol)
            return
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("Margin check failed for %s: %s", instrument.symbol, exc)
        if gateway.available_balance() < ref_price * qty:
            return
    correlation_id = f"ema{instrument.security_id}{int(time.time())}"[:30]
    kwargs: dict[str, Any] = {
        "security_id": instrument.security_id,
        "exchange_segment": instrument.exchange_segment,
        "transaction_type": "BUY",
        "quantity": qty,
        "order_type": cfg.order_type,
        "product_type": cfg.product_type,
        "price": price,
        "validity": "DAY",
        "tag": correlation_id,
    }
    try:
        placed = gateway.place_order(**kwargs)
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("LIVE entry submission uncertain for %s: %s", instrument.symbol, exc)
        recovered = gateway.get_order_by_correlation(correlation_id)
        if not recovered:
            LOGGER.error("No broker order found after uncertain submission; not retrying.")
            return
        placed = recovered
    order_id = str(placed.get("orderId") or placed.get("order_id") or "")
    if not order_id:
        LOGGER.error("LIVE entry did not return an order id; reconciling by correlation id")
        recovered = gateway.get_order_by_correlation(correlation_id)
        if not recovered:
            return
        order_id = str(recovered.get("orderId") or "")
        placed = recovered
    status_payload = wait_for_fill(cfg, gateway, order_id, correlation_id)
    filled = filled_quantity(status_payload)
    status = str(status_payload.get("orderStatus") or "").upper()
    if filled <= 0 or status not in {"TRADED", "PART_TRADED"}:
        LOGGER.warning(
            "LIVE entry for %s was not filled. status=%s filled=%s",
            instrument.symbol,
            status,
            filled,
        )
        return
    fill_price = average_price(status_payload, ref_price)
    stop = round_to_tick(
        initial_stop(fill_price, atr, cfg.atr_stop_multiplier), instrument.tick_size
    )
    target = round_to_tick(
        target_price(fill_price, stop, cfg.target_r_multiple), instrument.tick_size
    )
    charges = estimate_charges(cfg, "BUY", filled, fill_price)
    position = open_long(
        cfg,
        state,
        instrument,
        fill_price,
        filled,
        stop,
        target,
        atr,
        now_ist(),
        signal_ts,
        charges,
        0.0,
    )
    place_protective_stop(cfg, gateway, state, instrument, position)


def place_protective_stop(
    cfg: AppConfig,
    gateway: DhanGateway,
    state: PortfolioState,
    instrument: Instrument,
    position: Position,
) -> None:
    trigger = round_to_tick(position.stop_price, instrument.tick_size)
    limit_price = (
        round_to_tick(trigger * (1.0 - cfg.limit_offset_percent / 100.0), instrument.tick_size)
        if cfg.protective_order_type == "STOP_LOSS"
        else 0.0
    )
    correlation_id = f"sl{instrument.security_id}{int(time.time())}"[:30]
    try:
        placed = gateway.place_order(
            security_id=instrument.security_id,
            exchange_segment=instrument.exchange_segment,
            transaction_type="SELL",
            quantity=position.quantity,
            order_type=cfg.protective_order_type,
            product_type=cfg.product_type,
            price=limit_price,
            trigger_price=trigger,
            validity="DAY",
            tag=correlation_id,
        )
        order_id = str(placed.get("orderId") or "")
        if not order_id:
            raise RuntimeError("Protective order returned no order id")
        verified = gateway.get_order(order_id)
        status = str(verified.get("orderStatus") or "").upper()
        if status in {"REJECTED", "CANCELLED"}:
            raise RuntimeError(f"Protective order status {status}")
        position.protective_order_id = order_id
        LOGGER.info("Protective stop placed for %s order_id=%s", position.symbol, order_id)
    except Exception as exc:  # noqa: BLE001
        LOGGER.error(
            "Protective stop could not be placed/verified for %s: %s. "
            "Blocking new entries and attempting a controlled exit.",
            position.symbol,
            exc,
        )
        state.block_new_entries = True
        emergency_live_exit(cfg, gateway, state, instrument, position, "PROTECTIVE_ORDER_FAILURE")


def cancel_protective(gateway: DhanGateway, position: Position) -> None:
    if not position.protective_order_id:
        return
    try:
        current = gateway.get_order(position.protective_order_id)
        status = str(current.get("orderStatus") or "").upper()
        if status in {"PENDING", "TRANSIT", "PART_TRADED"}:
            gateway.cancel_order(position.protective_order_id)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("Unable to cancel protective order %s: %s", position.protective_order_id, exc)


def emergency_live_exit(
    cfg: AppConfig,
    gateway: DhanGateway,
    state: PortfolioState,
    instrument: Instrument,
    position: Position,
    reason: str,
) -> None:
    cancel_protective(gateway, position)
    ltp = position.entry_price
    try:
        quotes = gateway.quote_snapshot([instrument])
        quote = quotes.get(instrument.symbol) or {}
        ltp = float(quote.get("last_price") or quote.get("LTP") or ltp)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("Quote unavailable for emergency exit: %s", exc)
    price = live_limit_price(cfg, instrument, "SELL", ltp) if cfg.order_type == "LIMIT" else 0.0
    correlation_id = f"ex{instrument.security_id}{int(time.time())}"[:30]
    try:
        placed = gateway.place_order(
            security_id=instrument.security_id,
            exchange_segment=instrument.exchange_segment,
            transaction_type="SELL",
            quantity=position.quantity,
            order_type=cfg.order_type,
            product_type=cfg.product_type,
            price=price,
            validity="DAY",
            tag=correlation_id,
        )
        order_id = str(placed.get("orderId") or "")
        status_payload = wait_for_fill(cfg, gateway, order_id, correlation_id) if order_id else {}
        filled = filled_quantity(status_payload)
        if filled <= 0:
            LOGGER.error("Emergency exit for %s was not confirmed filled", position.symbol)
            state.block_new_entries = True
            return
        fill_price = average_price(status_payload, price or ltp)
        charges = estimate_charges(cfg, "SELL", filled, fill_price)
        close_long(cfg, state, position, fill_price, now_ist(), reason, charges, 0.0)
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("Emergency exit failed for %s: %s", position.symbol, exc)
        state.block_new_entries = True


def sync_protective_fill(
    cfg: AppConfig,
    gateway: DhanGateway,
    state: PortfolioState,
    instrument: Instrument,
    position: Position,
) -> bool:
    if not position.protective_order_id:
        return False
    try:
        order = gateway.get_order(position.protective_order_id)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("Protective order status unavailable: %s", exc)
        return False
    status = str(order.get("orderStatus") or "").upper()
    filled = filled_quantity(order)
    if status == "TRADED" and filled > 0:
        fill_price = average_price(order, position.stop_price)
        charges = estimate_charges(cfg, "SELL", filled, fill_price)
        close_long(cfg, state, position, fill_price, now_ist(), "STOP_LOSS", charges, 0.0)
        return True
    if status in {"REJECTED", "CANCELLED"}:
        LOGGER.error("Protective order for %s is %s", position.symbol, status)
        state.block_new_entries = True
        emergency_live_exit(cfg, gateway, state, instrument, position, "PROTECTIVE_ORDER_LOST")
        return True
    return False


def refresh_live_buffers(
    cfg: AppConfig,
    gateway: DhanGateway,
    instruments: list[Instrument],
    buffers: dict[str, list[Candle]],
) -> None:
    today = now_ist().date()
    start = today - timedelta(days=max(cfg.backtest_warmup_days, 5))
    now = now_ist()
    for instrument in instruments:
        candles = fetch_history_range(gateway, instrument, start, today)
        buffers[instrument.symbol] = completed_only(
            candles, cfg.timeframe_minutes, now
        )[-cfg.candle_buffer_size :]


def quote_fresh(quote: dict[str, Any], cfg: AppConfig) -> bool:
    raw = quote.get("last_trade_time") or quote.get("LTT") or quote.get("timestamp")
    if not raw:
        return True
    try:
        if isinstance(raw, (int, float)):
            ts = datetime.fromtimestamp(float(raw), tz=timezone.utc).astimezone(IST)
        else:
            ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=IST)
            ts = ts.astimezone(IST)
        return (now_ist() - ts).total_seconds() <= cfg.max_data_age_seconds
    except Exception:  # noqa: BLE001
        return True


def run_paper_or_live(
    cfg: AppConfig,
    gateway: DhanGateway,
    instruments: list[Instrument],
    live: bool,
) -> None:
    if live:
        print("LIVE MODE - REAL ORDERS MAY BE PLACED AFTER CONFIRMATION")
    else:
        print("PAPER MODE - NO REAL ORDERS WILL BE PLACED")
        LOGGER.info("PAPER MODE - NO REAL ORDERS WILL BE PLACED")

    recovered = load_state(cfg)
    state = recovered if recovered is not None else new_state(cfg)
    if live:
        confirm_live_startup(cfg, instruments)
        gateway.verify_connectivity()
        reconcile_live_startup(cfg, gateway, state, instruments)
    else:
        gateway.verify_connectivity()

    instrument_map = {item.symbol: item for item in instruments}
    buffers: dict[str, list[Candle]] = {item.symbol: [] for item in instruments}
    refresh_live_buffers(cfg, gateway, instruments, buffers)
    last_history_refresh = time.time()
    last_candle_ts: dict[str, str] = {
        symbol: (buf[-1].ts.isoformat() if buf else "")
        for symbol, buf in buffers.items()
    }
    last_prices: dict[str, float] = {}
    last_status_print = 0.0
    last_strategy_run = 0.0
    loop_sleep = min(cfg.poll_interval_seconds, cfg.status_interval_seconds)

    while not SHUTDOWN_REQUESTED:
        now = now_ist()
        reset_session_counters(state, now.date().isoformat())
        trading_day = is_trading_day(cfg, now.date())
        status_due = (time.time() - last_status_print) >= cfg.status_interval_seconds
        strategy_due = (time.time() - last_strategy_run) >= cfg.poll_interval_seconds
        quotes: dict[str, dict[str, Any]] = {}
        fresh_map: dict[str, bool] = {}

        if trading_day and (status_due or strategy_due):
            try:
                quotes = gateway.quote_snapshot(instruments)
            except Exception as exc:  # noqa: BLE001
                LOGGER.error("Quote retrieval failed: %s", exc)
                quotes = {}
            for instrument in instruments:
                quote = quotes.get(instrument.symbol) or {}
                ltp = quote.get("last_price") or quote.get("LTP") or quote.get("ltp")
                if ltp is None:
                    fresh_map[instrument.symbol] = False
                    continue
                last_prices[instrument.symbol] = float(ltp)
                fresh_map[instrument.symbol] = quote_fresh(quote, cfg)

        if trading_day and not strategy_due:
            mark_to_market(state, last_prices)
            if status_due:
                print_status_block(cfg, state, last_prices, now, live_quotes=True)
                last_status_print = time.time()
            time.sleep(loop_sleep)
            continue
        elif not quotes and strategy_due:
            mark_to_market(state, last_prices)
            if status_due:
                print_status_block(cfg, state, last_prices, now, live_quotes=True)
                last_status_print = time.time()
            time.sleep(loop_sleep)
            continue

        if not trading_day:
            mark_to_market(state, last_prices)
            if status_due:
                print_status_block(cfg, state, last_prices, now, live_quotes=True)
                last_status_print = time.time()
            time.sleep(loop_sleep)
            continue

        refresh_due = (time.time() - last_history_refresh) >= max(
            cfg.poll_interval_seconds, float(cfg.timeframe_minutes * 60)
        )
        if refresh_due:
            try:
                refresh_live_buffers(cfg, gateway, instruments, buffers)
                last_history_refresh = time.time()
            except Exception as exc:  # noqa: BLE001
                LOGGER.error("Candle refresh failed: %s", exc)

        for instrument in instruments:
            buf = buffers.get(instrument.symbol) or []
            if not buf:
                continue
            candle = buf[-1]
            last_prices.setdefault(instrument.symbol, candle.close)
            fresh = fresh_map.get(instrument.symbol, False) and data_is_fresh(buf, cfg, now)
            new_candle = last_candle_ts.get(instrument.symbol) != candle.ts.isoformat()
            if new_candle:
                last_candle_ts[instrument.symbol] = candle.ts.isoformat()
                if live and instrument.symbol in state.positions:
                    sync_protective_fill(
                        cfg, gateway, state, instrument, state.positions[instrument.symbol]
                    )
                if not live:
                    manage_open_position_on_candle(
                        cfg, state, instrument, buf, candle, fill_model="PAPER"
                    )
                else:
                    position = state.positions.get(instrument.symbol)
                    if position is not None:
                        snap = latest_indicators(cfg, buf)
                        if snap is not None:
                            update_trailing_stop(position, candle, snap.atr, cfg)
                            position.candles_held += 1
                            ltp = last_prices.get(instrument.symbol, candle.close)
                            reason = None
                            if ltp <= position.stop_price:
                                reason = "STOP_LOSS"
                            elif ltp >= position.target_price:
                                reason = "TARGET"
                            elif long_exit_cross(snap):
                                reason = "OPPOSITE_CROSS"
                            elif position.candles_held >= cfg.max_holding_candles:
                                reason = "MAX_HOLD"
                            elif past_eod_exit(cfg, now):
                                reason = "EOD_EXIT"
                            if reason:
                                emergency_live_exit(
                                    cfg, gateway, state, instrument, position, reason
                                )
                            elif (
                                position.protective_order_id
                                and position.trailing_active
                            ):
                                try:
                                    gateway.modify_order(
                                        order_id=position.protective_order_id,
                                        order_type=cfg.protective_order_type,
                                        leg_name=None,
                                        quantity=position.quantity,
                                        price=round_to_tick(
                                            position.stop_price
                                            * (1.0 - cfg.limit_offset_percent / 100.0),
                                            instrument.tick_size,
                                        )
                                        if cfg.protective_order_type == "STOP_LOSS"
                                        else 0.0,
                                        trigger_price=round_to_tick(
                                            position.stop_price, instrument.tick_size
                                        ),
                                        disclosed_quantity=0,
                                        validity="DAY",
                                    )
                                except Exception as exc:  # noqa: BLE001
                                    LOGGER.error(
                                        "Failed to trail protective stop for %s: %s",
                                        instrument.symbol,
                                        exc,
                                    )
                                    state.block_new_entries = True

                snap = latest_indicators(cfg, buf)
                if snap and long_entry_signal(candle, snap):
                    key = signal_key(instrument.symbol, candle, "ENTRY")
                    reason = reject_new_entry_reason(
                        cfg, state, instrument.symbol, now, fresh
                    )
                    if reason:
                        remember_signal(state, key)
                        LOGGER.info("Entry rejected for %s: %s", instrument.symbol, reason)
                    elif remember_signal(state, key):
                        if live:
                            place_live_entry(
                                cfg,
                                gateway,
                                state,
                                instrument,
                                last_prices[instrument.symbol],
                                snap.atr,
                                candle.ts.isoformat(),
                            )
                        else:
                            stop = initial_stop(
                                last_prices[instrument.symbol],
                                snap.atr,
                                cfg.atr_stop_multiplier,
                            )
                            if stop > 0:
                                execute_simulated_entry(
                                    cfg,
                                    state,
                                    instrument,
                                    last_prices[instrument.symbol],
                                    snap.atr,
                                    now,
                                    candle.ts.isoformat(),
                                    state.cash,
                                )

            if not live and instrument.symbol in state.positions:
                position = state.positions[instrument.symbol]
                ltp = last_prices.get(instrument.symbol)
                if ltp is not None:
                    if ltp <= position.stop_price or ltp >= position.target_price or past_eod_exit(cfg, now):
                        reason = (
                            "EOD_EXIT"
                            if past_eod_exit(cfg, now)
                            else ("STOP_LOSS" if ltp <= position.stop_price else "TARGET")
                        )
                        fill = round_to_tick(
                            apply_slippage(ltp, "SELL", cfg.slippage_percent),
                            instrument.tick_size,
                        )
                        charges = estimate_charges(cfg, "SELL", position.quantity, fill)
                        close_long(
                            cfg, state, position, fill, now, reason, charges, abs(fill - ltp) * position.quantity
                        )

            if live and past_eod_exit(cfg, now) and instrument.symbol in state.positions:
                emergency_live_exit(
                    cfg,
                    gateway,
                    state,
                    instrument,
                    state.positions[instrument.symbol],
                    "EOD_EXIT",
                )

        mark_to_market(state, last_prices)
        save_state(cfg, state)
        last_strategy_run = time.time()
        if past_eod_exit(cfg, now) and not state.positions:
            LOGGER.info("Session complete and flat. Continuing to monitor until shutdown.")
        if (time.time() - last_status_print) >= cfg.status_interval_seconds:
            print_status_block(cfg, state, last_prices, now_ist(), live_quotes=True)
            last_status_print = time.time()
        time.sleep(loop_sleep)

    save_state(cfg, state)
    print(performance_report(cfg, state))
    LOGGER.info("Application shutdown complete")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    require_python()
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    setup_logging(cfg)
    install_signal_handlers()
    LOGGER.info("Application startup")
    LOGGER.info("Python interpreter: %s", sys.version.split()[0])
    LOGGER.info("Trading mode: %s", cfg.trading_mode)
    print(configuration_summary(cfg))

    if cfg.validate_only:
        print("VALIDATE_ONLY is enabled. Configuration is valid. Exiting without trading.")
        if cfg.credentials_present:
            try:
                instruments = build_universe(cfg)
                print(f"Resolved {len(instruments)} instruments from verified Dhan data.")
            except Exception as exc:  # noqa: BLE001
                LOGGER.error("Instrument validation failed: %s", exc)
                return 3
        else:
            print("Credentials are placeholders; instrument resolution was skipped.")
        return 0

    pid_path: Path | None = None
    try:
        pid_path = acquire_pid_file(cfg)
        instruments = build_universe(cfg)
        gateway = DhanGateway(cfg)
        if cfg.trading_mode == "BACKTEST":
            run_backtest(cfg, gateway, instruments)
        elif cfg.trading_mode == "PAPER":
            run_paper_or_live(cfg, gateway, instruments, live=False)
        elif cfg.trading_mode == "LIVE":
            run_paper_or_live(cfg, gateway, instruments, live=True)
        else:
            raise RuntimeError(f"Unsupported mode {cfg.trading_mode}")
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("Fatal error: %s", exc)
        LOGGER.debug(traceback.format_exc())
        return 1
    finally:
        if pid_path is not None:
            release_pid_file(pid_path)
    LOGGER.info("Application exit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
