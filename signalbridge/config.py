# config loading. be strict here, a typo in a risk setting is expensive
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


class ConfigError(ValueError):
    pass


@dataclass
class Server:
    host: str = "127.0.0.1"
    port: int = 8080
    webhook_secret: str = ""
    executor_token: str = ""
    admin_token: str = ""
    database: str = "signalbridge.db"


@dataclass
class Required:
    source: str = ""
    classes: list[str] = field(default_factory=list)  # empty = any class


@dataclass
class Strategy:
    name: str = "default"
    symbol: str = "XAUUSD"
    timeframe: int = 1                  # minutes
    required: list[Required] = field(default_factory=list)
    window_bars: int = 3                # confirmations must be within N candles
    max_signal_age_sec: int = 30        # measured from candle close
    htf_timeframe: int = 0              # 0 = no higher-timeframe filter
    htf_valid_bars: int = 2
    allow_long: bool = True
    allow_short: bool = True
    timezone: str = "Europe/London"
    sessions: list[str] = field(default_factory=list)   # "08:00-17:00"; empty = always
    weekdays: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])
    blocked_zones: list[dict] = field(default_factory=list)  # {low, high, block: buy|sell|both}
    cooldown_sec: int = 60


@dataclass
class News:
    file: str = ""                      # CSV "ISO-8601 time,impact,title"; empty = filter off
    before_min: int = 15
    after_min: int = 15
    max_file_age_hours: int = 168       # fail safe when the calendar is stale


@dataclass
class Risk:
    risk_percent: float = 1.0           # per signal, split across legs
    max_open_risk_percent: float = 2.0
    daily_loss_percent: float = 3.0
    flatten_on_daily_loss: bool = False
    max_margin_percent: float = 30.0
    max_positions: int = 5
    targets_r: list[float] = field(default_factory=lambda: [1.0, 2.0])  # one leg per target
    stop_mode: str = "signal"           # "signal" (alert sends sl) | "distance"
    stop_distance: float = 0.0          # price units, for stop_mode=distance
    min_stop_distance: float = 0.0
    max_stop_distance: float = 0.0      # 0 = no limit
    max_spread: float = 0.0             # price units; 0 = no limit
    max_deviation: float = 0.0          # max adverse move from signal price; 0 = off
    breakeven_at_r: float = 1.0         # 0 = off
    breakeven_offset: float = 0.0
    trailing_distance: float = 0.0      # price units; 0 = off


@dataclass
class Account:
    id: str = ""
    symbols: dict[str, str] = field(default_factory=dict)  # signal symbol -> broker symbol
    enabled: bool = True


@dataclass
class Notify:
    telegram_token: str = ""
    telegram_chat_id: str = ""
    webhook_url: str = ""


@dataclass
class Config:
    server: Server = field(default_factory=Server)
    strategies: list[Strategy] = field(default_factory=list)
    risk: Risk = field(default_factory=Risk)
    news: News = field(default_factory=News)
    accounts: list[Account] = field(default_factory=list)
    notify: Notify = field(default_factory=Notify)
    command_ttl_sec: int = 20
    executor_timeout_sec: int = 15
    base_dir: Path = Path(".")

    def account(self, account_id: str) -> Account | None:
        return next((a for a in self.accounts if a.id == account_id), None)


def _build(cls: type, data: Any, path: str) -> Any:
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected an object")
    defaults = cls()
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known - {"_comment"}
    if unknown:
        raise ConfigError(f"{path}: unknown keys {sorted(unknown)}")
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        if key == "_comment":
            continue
        current = getattr(defaults, key)
        if isinstance(current, bool):
            ok = isinstance(value, bool)
        elif isinstance(current, (int, float)):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            ok = ok and -1e12 <= value <= 1e12     # also throws out nan, inf and silly big ints
            if ok and isinstance(current, int):
                ok = float(value).is_integer()
                value = int(value) if ok else value
        elif isinstance(current, Path):
            ok = False
        elif isinstance(current, str):
            ok = isinstance(value, str)
        elif isinstance(current, list):
            ok = isinstance(value, list)
        else:
            ok = isinstance(value, dict)
        if not ok:
            raise ConfigError(f"{path}.{key}: wrong type {type(value).__name__}")
        kwargs[key] = value
    return cls(**kwargs)


def parse(data: dict, base_dir: Path = Path(".")) -> Config:
    data = {k: v for k, v in data.items() if k != "_comment"}
    allowed = {"server", "strategies", "risk", "news", "accounts", "notify",
               "command_ttl_sec", "executor_timeout_sec"}
    if set(data) - allowed:
        raise ConfigError(f"unknown keys {sorted(set(data) - allowed)}")
    cfg = Config(base_dir=base_dir)
    cfg.server = _build(Server, data.get("server", {}), "server")
    cfg.risk = _build(Risk, data.get("risk", {}), "risk")
    cfg.news = _build(News, data.get("news", {}), "news")
    cfg.notify = _build(Notify, data.get("notify", {}), "notify")
    for name in ("accounts", "strategies"):
        if not isinstance(data.get(name, []), list):
            raise ConfigError(f"{name}: expected a list")
    cfg.accounts = [_build(Account, a, f"accounts[{i}]") for i, a in enumerate(data.get("accounts", []))]
    for name in ("command_ttl_sec", "executor_timeout_sec"):
        value = data.get(name, getattr(cfg, name))
        if not isinstance(value, int) or isinstance(value, bool):
            raise ConfigError(f"{name}: expected a whole number")
        setattr(cfg, name, value)
    for i, raw in enumerate(data.get("strategies", [])):
        s = _build(Strategy, raw, f"strategies[{i}]")
        s.required = [_build(Required, r, f"strategies[{i}].required") for r in s.required]
        cfg.strategies.append(s)
    # env vars win, so secrets can stay out of the json
    for attr in ("webhook_secret", "executor_token", "admin_token"):
        setattr(cfg.server, attr, os.environ.get(f"SB_{attr.upper()}", getattr(cfg.server, attr)))
    cfg.notify.telegram_token = os.environ.get("SB_TELEGRAM_TOKEN", cfg.notify.telegram_token)
    validate(cfg)
    return cfg


def _hhmm(text: str) -> int:
    hours, minutes = text.split(":")
    value = int(hours) * 60 + int(minutes)
    if not 0 <= value <= 24 * 60 or not 0 <= int(minutes) < 60:
        raise ValueError(text)
    return value


def session_bounds(text: str) -> tuple[int, int]:
    start, end = text.split("-")
    return _hhmm(start), _hhmm(end)


def _name(value: object) -> bool:
    # these end up in the line protocol and the db, so no separators or junk
    return isinstance(value, str) and value.isprintable() and 0 < len(value) <= 64 and "|" not in value


def _check_types(cfg: Config) -> None:
    for i, a in enumerate(cfg.accounts):
        if not _name(a.id) or not all(_name(k) and _name(v) for k, v in a.symbols.items()):
            raise ConfigError(f"accounts[{i}]: id and symbols must be plain text")
    for i, s in enumerate(cfg.strategies):
        ok = (_name(s.name) and _name(s.symbol)
              and all(_name(q.source) and all(_name(str(c)) for c in q.classes) for q in s.required)
              and all(type(d) is int and 0 <= d <= 6 for d in s.weekdays)
              and all(isinstance(x, str) for x in s.sessions))
        if not ok:
            raise ConfigError(f"strategies[{i}]: bad name, symbol, source, weekdays or sessions")


def validate(cfg: Config) -> None:
    _check_types(cfg)
    errors: list[str] = []
    secrets = [cfg.server.webhook_secret, cfg.server.executor_token, cfg.server.admin_token]
    if any(len(s) < 16 or s.startswith("CHANGE_ME") for s in secrets):
        errors.append("server secrets must be set and at least 16 characters")
    if len(set(secrets)) != 3:
        errors.append("webhook_secret, executor_token and admin_token must differ")
    r = cfg.risk
    if not 0 < r.risk_percent <= 5:
        errors.append("risk.risk_percent must be in (0, 5]")
    if not r.risk_percent <= r.max_open_risk_percent <= 20:
        errors.append("risk.max_open_risk_percent must be >= risk_percent and <= 20")
    if not 0 < r.daily_loss_percent <= 50:
        errors.append("risk.daily_loss_percent must be in (0, 50]")
    if not 0 < r.max_margin_percent <= 100:
        errors.append("risk.max_margin_percent must be in (0, 100]")
    if not 1 <= r.max_positions <= 50:
        errors.append("risk.max_positions must be 1..50")
    if not r.targets_r or len(r.targets_r) > r.max_positions or not all(
            isinstance(t, (int, float)) and t > 0 for t in r.targets_r):
        errors.append("risk.targets_r must be 1..max_positions positive numbers")
    if r.stop_mode not in ("signal", "distance"):
        errors.append("risk.stop_mode must be 'signal' or 'distance'")
    if r.stop_mode == "distance" and r.stop_distance <= 0:
        errors.append("risk.stop_distance must be > 0 for stop_mode=distance")
    for name in ("min_stop_distance", "max_stop_distance", "max_spread", "max_deviation",
                 "breakeven_at_r", "breakeven_offset", "trailing_distance"):
        if getattr(r, name) < 0:
            errors.append(f"risk.{name} must be >= 0")
    if not cfg.strategies:
        errors.append("at least one strategy is required")
    names = [s.name for s in cfg.strategies]
    if len(set(names)) != len(names):
        errors.append("strategy names must be unique")
    for s in cfg.strategies:
        if not s.required or any(not q.source for q in s.required):
            errors.append(f"{s.name}: 'required' must list at least one source")
        if s.timeframe < 1 or s.window_bars < 1 or s.max_signal_age_sec < 1:
            errors.append(f"{s.name}: timeframe, window_bars, max_signal_age_sec must be >= 1")
        if s.htf_timeframe and s.htf_timeframe <= s.timeframe:
            errors.append(f"{s.name}: htf_timeframe must exceed timeframe")
        try:
            ZoneInfo(s.timezone)
            for session in s.sessions:
                session_bounds(session)
        except (KeyError, ValueError, TypeError, AttributeError, OSError):
            errors.append(f"{s.name}: invalid timezone or session")
        for zone in s.blocked_zones:
            if not (isinstance(zone, dict) and isinstance(zone.get("low"), (int, float))
                    and isinstance(zone.get("high"), (int, float)) and zone["low"] < zone["high"]
                    and zone.get("block", "both") in ("buy", "sell", "both")):
                errors.append(f"{s.name}: bad blocked zone {zone}")
    ids = [a.id for a in cfg.accounts]
    if not ids or len(set(ids)) != len(ids) or any(not i or "|" in i for i in ids):
        errors.append("accounts need unique non-empty ids")
    if cfg.command_ttl_sec < 2 or cfg.executor_timeout_sec < 3:
        errors.append("command_ttl_sec >= 2 and executor_timeout_sec >= 3 required")
    if errors:
        raise ConfigError("; ".join(errors))


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    return parse(data, path.resolve().parent)
