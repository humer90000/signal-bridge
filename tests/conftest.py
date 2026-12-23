from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from signalbridge.config import parse
from signalbridge.engine import Conflict, Engine
from signalbridge.models import parse_signal
from signalbridge.protocol import parse_snapshot
from signalbridge.sim import Executor, SimBroker
from signalbridge.store import Store

# a random wednesday, 10:00:05 utc
NOW = datetime(2026, 9, 16, 10, 0, 5, tzinfo=timezone.utc).timestamp()
SECRETS = {"webhook_secret": "w" * 24, "executor_token": "e" * 24, "admin_token": "a" * 24}


class Clock:
    def __init__(self, start: float = NOW):
        self.now = start

    def __call__(self) -> float:
        return self.now


def config_dict(**over) -> dict:
    data = {
        "server": dict(SECRETS),
        "accounts": [{"id": "demo"}],
        "strategies": [{"name": "gold", "symbol": "XAUUSD", "timeframe": 1, "window_bars": 3,
                        "required": [{"source": "lux", "classes": ["3", "4"]}, {"source": "swift"}],
                        "timezone": "UTC", "cooldown_sec": 0}],
        "risk": {},
    }
    for key, value in over.items():
        if key == "strategy":
            data["strategies"][0].update(value)
        elif key == "risk":
            data["risk"].update(value)
        else:
            data[key] = value
    return data


class World:
    # engine + fake mt5, fake clock, breakable network

    def __init__(self, tmp_path: Path, broker: SimBroker | None = None, **over):
        self.tmp = tmp_path
        self.clock = Clock()
        self.cfg = parse(config_dict(**over), tmp_path)
        self.notes: list[str] = []
        self.broker = broker or SimBroker()
        self.fault = ""          # "request" | "reply" | "truncate"
        self.boot_server()
        self.boot_executor()

    def boot_server(self) -> None:
        self.store = Store(str(self.tmp / "db.sqlite"))
        self.engine = Engine(self.cfg, self.store, self.clock, self.notes.append)

    def boot_executor(self) -> None:
        self.executor = Executor(self.broker, "demo", self.tmp / "journal.json", self.transport,
                                 lambda: self.clock.now)

    def transport(self, body: str) -> str:
        fault = self.fault
        if fault == "request":
            raise OSError("network down")
        try:
            reply = self.engine.sync(parse_snapshot(body))
        except Conflict as exc:          # HTTP 409 for a freshly restarted executor
            raise OSError("409") from exc
        if fault == "reply":
            raise OSError("connection reset")
        if fault == "truncate":
            return reply[: len(reply) // 2]
        return reply

    def cycle(self, n: int = 1, advance: float = 1.0) -> None:
        for _ in range(n):
            self.clock.now += advance
            try:
                self.executor.cycle()
            except OSError:
                pass

    def alert(self, source: str, action: str = "buy", cls: str = "", offset: int = 0, **extra) -> dict:
        # offset = how many candles back
        bar = int(self.clock.now // 60) * 60 - 60 * (1 + offset)
        data = {"source": source, "symbol": "XAUUSD", "action": action, "class": cls,
                "timeframe": "1", "bar_time": bar, "price": 2650.0,
                "sl": 2645.0 if action == "buy" else 2655.0}
        data.update(extra)
        return self.engine.on_signal(parse_signal(data))

    def setup(self, action: str = "buy", **extra) -> dict:
        self.alert("lux", action, "3", **extra)
        return self.alert("swift", action, **extra)

    def orders(self, type_: str = "OPEN") -> list[dict]:
        return self.store.all("SELECT * FROM orders WHERE type=? ORDER BY created, id", type_)

    def statuses(self) -> list[str]:
        return [o["status"] for o in self.orders()]


def reason(outcome: dict) -> str:
    return outcome.get("reason") or outcome["results"][0]["reason"]


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.cycle(2)            # executor reports account and instrument specs
    yield w
    w.store.close()


@pytest.fixture
def make_world(tmp_path):
    built = []

    def build(**over):
        w = World(tmp_path, **over)
        w.cycle(2)
        built.append(w)
        return w
    yield build
    for w in built:
        w.store.close()
