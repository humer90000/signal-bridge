# entry filters. sizing is in risk.py
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config, Strategy, session_bounds
from .models import Signal
from .store import Store

FUTURE_TOLERANCE_SEC = 5


def freshness(strategy: Strategy, signal: Signal, now: float) -> str | None:
    age = now - signal.close_time
    if age < -FUTURE_TOLERANCE_SEC:
        return "candle_not_closed"
    if age > strategy.max_signal_age_sec:
        return "stale_signal"
    return None


def confirmations(store: Store, strategy: Strategy, signal: Signal) -> tuple[str | None, list[str]]:
    # all sources have to agree within the last N candles
    oldest = signal.bar_time - (strategy.window_bars - 1) * strategy.timeframe * 60
    keys: list[str] = []
    for need in strategy.required:
        rows = store.all(
            "SELECT key, action, class, used FROM signals WHERE source=? AND symbol=? AND timeframe=?"
            " AND kind='entry' AND bar_time BETWEEN ? AND ? ORDER BY bar_time DESC, received DESC",
            need.source.lower(), strategy.symbol.upper(), strategy.timeframe, oldest, signal.bar_time)
        rows = [r for r in rows if not need.classes or r["class"] in [str(c) for c in need.classes]]
        if not rows:
            return f"waiting_for:{need.source}", []
        latest = rows[0]   # a newer opposite signal cancels an older agreeing one
        if latest["action"] != signal.action:
            return f"disagreement:{need.source}", []
        if strategy.name in latest["used"].split(","):
            return f"already_used:{need.source}", []
        keys.append(latest["key"])
    return None, keys


def htf_filter(store: Store, strategy: Strategy, signal: Signal, now: float) -> str | None:
    if not strategy.htf_timeframe:
        return None
    row = store.one(
        "SELECT action, bar_time FROM signals WHERE kind='bias' AND symbol=? AND timeframe=?"
        " ORDER BY bar_time DESC, received DESC LIMIT 1",
        strategy.symbol.upper(), strategy.htf_timeframe)
    if not row:
        return "htf_bias_unavailable"
    valid = strategy.htf_valid_bars * strategy.htf_timeframe * 60
    if now - (row["bar_time"] + strategy.htf_timeframe * 60) > valid:
        return "htf_bias_stale"
    return None if row["action"] == signal.action else "htf_bias_against"


def session_filter(strategy: Strategy, now: float) -> str | None:
    local = datetime.fromtimestamp(now, ZoneInfo(strategy.timezone))
    minute = local.hour * 60 + local.minute
    if not strategy.sessions:
        return None if local.weekday() in strategy.weekdays else "outside_session"
    for text in strategy.sessions:
        start, end = session_bounds(text)
        if start <= end:
            inside, day = start <= minute < end, local.weekday()
        else:  # overnight: the weekday is the one on which the session started
            inside = minute >= start or minute < end
            day = local.weekday() if minute >= start else (local.weekday() - 1) % 7
        if inside and day in strategy.weekdays:
            return None
    return "outside_session"


def news_filter(cfg: Config, now: float) -> str | None:
    if not cfg.news.file:
        return None
    path = Path(cfg.news.file)
    if not path.is_absolute():
        path = cfg.base_dir / path
    try:
        if now - path.stat().st_mtime > cfg.news.max_file_age_hours * 3600:
            return "news_calendar_stale"
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle):
                if not row or row[0].startswith("#"):
                    continue
                event = datetime.fromisoformat(row[0].strip().replace("Z", "+00:00"))
                if event.tzinfo is None:
                    return "news_calendar_invalid"
                delta = now - event.timestamp()
                if -cfg.news.before_min * 60 <= delta <= cfg.news.after_min * 60:
                    return "news_blackout"
    except FileNotFoundError:
        return "news_calendar_missing"
    except (OSError, ValueError, UnicodeError):
        return "news_calendar_invalid"
    return None


def zone_filter(strategy: Strategy, side: str, price: float) -> str | None:
    for zone in strategy.blocked_zones:
        if zone["low"] <= price <= zone["high"] and zone.get("block", "both") in (side, "both"):
            return "blocked_price_zone"
    return None
