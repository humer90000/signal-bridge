# alert parsing
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timezone


class BadSignal(ValueError):
    pass


@dataclass(frozen=True)
class Signal:
    key: str
    source: str
    symbol: str
    action: str        # buy | sell  (bias signals set kind="bias")
    kind: str          # entry | bias
    signal_class: str
    timeframe: int     # minutes
    bar_time: float    # candle OPEN time, epoch seconds (TradingView {{time}})
    price: float | None
    sl: float | None

    @property
    def close_time(self) -> float:
        return self.bar_time + self.timeframe * 60


def _timeframe(value: object) -> int:
    text = str(value).strip().upper()
    special = {"D": 1440, "1D": 1440, "W": 10080, "1W": 10080}
    if text in special:
        return special[text]
    if len(text) > 6 or not text.isdecimal() or int(text) < 1:
        raise BadSignal("bad timeframe")
    return int(text)


def _time(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not 0 < value < 1e14:     # also catches nan and silly big ints
            raise BadSignal("bad bar_time")
        number = float(value)
        return number / 1000 if number > 1e11 else number
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise BadSignal("bad bar_time") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _price(value: object, name: str) -> float | None:
    if value in (None, "", "na", "NaN"):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise BadSignal(f"bad {name}") from exc
    if not math.isfinite(number) or number <= 0:
        raise BadSignal(f"bad {name}")
    return number


def _word(data: dict, name: str, default: str | None = None) -> str:
    value = data.get(name, default)
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise BadSignal(f"missing or bad field '{name}'")
    text = str(value).strip()
    if len(text) > 64 or not text.isprintable() or (not text and default is None):
        raise BadSignal(f"missing or bad field '{name}'")
    return text


def parse_signal(data: object) -> Signal:
    if not isinstance(data, dict):
        raise BadSignal("body must be a JSON object")
    action = _word(data, "action").lower()
    if action not in ("buy", "sell"):
        raise BadSignal("action must be buy or sell")
    kind = _word(data, "kind", "entry").lower()
    if kind not in ("entry", "bias"):
        raise BadSignal("kind must be entry or bias")
    source = _word(data, "source").lower()
    symbol = _word(data, "symbol").upper().split(":")[-1]
    signal_class = _word(data, "class", "")
    timeframe = _timeframe(data.get("timeframe"))
    bar_time = _time(data.get("bar_time"))
    # same thing from same source on same candle = duplicate (TV retries sometimes)
    raw = f"{source}|{symbol}|{action}|{kind}|{signal_class}|{timeframe}|{int(bar_time)}"
    return Signal(hashlib.sha256(raw.encode()).hexdigest()[:24], source, symbol, action, kind,
                  signal_class, timeframe, bar_time, _price(data.get("price"), "price"),
                  _price(data.get("sl"), "sl"))
