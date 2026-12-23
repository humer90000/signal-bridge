# compiles the actual .mq5 against a fake api and runs it against the real engine
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import SECRETS, config_dict

from signalbridge.config import parse
from signalbridge.engine import Conflict, Engine
from signalbridge.models import parse_signal
from signalbridge.protocol import parse_snapshot
from signalbridge.store import Store

ROOT = Path(__file__).parents[1]
HARNESS = ROOT / "tests" / "mql_harness"
pytestmark = pytest.mark.skipif(not shutil.which("g++") or sys.platform == "win32",
                                reason="needs g++ on a POSIX system")


@pytest.fixture(scope="module")
def binary(tmp_path_factory):
    out = tmp_path_factory.mktemp("ea")
    subprocess.run([sys.executable, str(HARNESS / "translate.py"),
                    str(ROOT / "mql5" / "SignalBridgeEA.mq5"), str(out / "ea.cpp")], check=True)
    subprocess.run(["g++", "-std=c++17", "-I", str(HARNESS), str(out / "ea.cpp"), "-o",
                    str(out / "ea")], check=True)
    return out / "ea"


class Terminal:
    def __init__(self, binary, tmp_path):
        self.binary, self.dir = binary, tmp_path
        data = config_dict(strategy={"weekdays": [0, 1, 2, 3, 4, 5, 6]}, command_ttl_sec=30)
        self.offset = 0.0
        self.engine = Engine(parse(data, tmp_path), Store(str(tmp_path / "db.sqlite")),
                             lambda: time.time() + self.offset)
        self.net = ""           # "down" | "lose_reply" | "truncate"
        self.opened, self.positions = 0, []
        self.start()

    def start(self):
        self.proc = subprocess.Popen([str(self.binary), str(self.dir), SECRETS["executor_token"]],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        # AccountId defaults to "demo" in the EA.

    def send(self, text):
        self.proc.stdin.write(text.encode())
        self.proc.stdin.flush()

    def command(self, text="TIMER"):
        self.send(text + "\n")
        while True:
            line = self.proc.stdout.readline().decode()
            if not line:
                self.proc.wait()
                return False                      # the terminal "crashed"
            if line.startswith("REQ "):
                size = int(line.split()[1])
                token = self.proc.stdout.readline().decode().strip()
                assert token == SECRETS["executor_token"]
                body = self.proc.stdout.read(size).decode()
                status, reply = 200, ""
                if self.net == "down":
                    status = -1
                else:
                    try:
                        reply = self.engine.sync(parse_snapshot(body))
                    except Conflict:
                        status = 409
                    if self.net == "lose_reply":
                        status, reply = -1, ""
                    elif self.net == "truncate":
                        reply = reply[: len(reply) // 2]
                raw = reply.encode()
                self.send(f"RES {status} {len(raw)}\n")
                self.proc.stdin.write(raw)
                self.proc.stdin.flush()
            elif line.startswith("STATE "):
                _, opened, count = line.split()
                self.opened = int(opened)
                self.positions = [self.proc.stdout.readline().decode().split() for _ in range(int(count))]
                assert self.proc.stdout.readline().strip() == b"END"
                return True

    def tick(self, n=1):
        for _ in range(n):
            self.command("ADVANCE 31000") if self.net else None     # step over the EA's backoff
            assert self.command()

    def setup(self):
        now = time.time() + self.offset
        bar = int(now // 60) * 60 - 60
        self.engine.cfg.strategies[0].max_signal_age_sec = 120
        for source, cls in (("lux", "3"), ("swift", "")):
            out = self.engine.on_signal(parse_signal({
                "source": source, "symbol": "XAUUSD", "action": "buy", "class": cls,
                "timeframe": 1, "bar_time": bar, "price": 2650, "sl": 2645}))
        return out

    def statuses(self):
        return [r["status"] for r in self.engine.store.all(
            "SELECT status FROM orders WHERE type='OPEN' ORDER BY id")]

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


@pytest.fixture
def terminal(binary, tmp_path):
    t = Terminal(binary, tmp_path)
    t.tick(2)
    yield t
    t.stop()


def test_ea_fills_with_stops(terminal):
    assert terminal.setup()["status"] == "accepted"
    terminal.tick(3)
    assert terminal.opened == 2 and terminal.statuses() == ["filled", "filled"]
    assert all(float(p[2]) > 0 and float(p[3]) > 0 for p in terminal.positions)


@pytest.mark.parametrize("fault", ["down", "lose_reply", "truncate"])
def test_ea_network_faults(terminal, fault):
    terminal.setup()
    terminal.net = fault
    assert terminal.command()
    assert terminal.opened == 0
    terminal.net = ""
    terminal.command("ADVANCE 3000")
    terminal.tick(3)
    assert terminal.opened == 2 and terminal.statuses() == ["filled", "filled"]


def test_ea_expired_order_is_not_sent(terminal):
    terminal.setup()
    terminal.net = "lose_reply"
    terminal.command()
    terminal.offset += 60
    terminal.net = ""
    terminal.command("ADVANCE 60000")
    terminal.tick(3)
    assert terminal.opened == 0 and terminal.statuses() == ["expired", "expired"]


@pytest.mark.parametrize("fault,opened", [("crash_before_send", 0), ("crash_after_send", 1)])
def test_ea_terminal_crash(terminal, fault, opened):
    terminal.setup()
    terminal.command("FAULT " + fault)
    assert not terminal.command()               # process died inside OrderSend
    terminal.offset += 300
    terminal.start()
    terminal.command("ADVANCE 300000")
    terminal.tick(5)
    assert terminal.opened == opened
    assert sorted(terminal.statuses()) == sorted(["filled" if opened else "failed", "expired"])


@pytest.mark.parametrize("fault,opened", [("timeout_fill", 2), ("timeout_nofill", 1)])
def test_ea_broker_timeout(terminal, fault, opened):
    terminal.setup()
    terminal.command("FAULT " + fault)
    terminal.tick(3)
    assert terminal.opened == opened
    if opened != 2:
        assert "unknown" in terminal.statuses()       # risk stays reserved
        terminal.offset += 200
        terminal.command("ADVANCE 200000")
        terminal.tick(3)
    assert sorted(terminal.statuses()) == (["filled", "filled"] if opened == 2 else ["failed", "filled"])


def test_ea_crash_then_stop_hit_before_restart(terminal):
    terminal.setup()
    terminal.command("FAULT crash_after_send")
    assert not terminal.command()
    # The broker closes the position by its stop while the terminal is down.
    state = (terminal.dir / "broker.state").read_text().split("\n")
    header = state[0].split()
    header[0] = "2640"
    state[0] = " ".join(header)
    (terminal.dir / "broker.state").write_text("\n".join(state))
    terminal.offset += 300
    terminal.start()
    terminal.command("PRICE 2640")
    terminal.command("ADVANCE 300000")
    terminal.tick(5)
    assert sorted(terminal.statuses()) == ["closed", "expired"] and terminal.opened == 1


def test_ea_rejection_with_hostile_message(terminal):
    terminal.setup()
    terminal.command("FAULT reject")
    terminal.tick(3)
    assert sorted(terminal.statuses()) == ["failed", "filled"]


def test_ea_restart_keeps_journal(terminal):
    terminal.setup()
    terminal.tick()
    assert terminal.command("RESTART")
    terminal.offset += 30
    terminal.tick(3)
    assert terminal.opened == 2 and terminal.statuses() == ["filled", "filled"]


def test_ea_local_emergency_stop(terminal):
    terminal.setup()
    terminal.command("EMERGENCY")
    terminal.tick(3)
    assert terminal.opened == 0


def test_ea_breakeven_and_flatten(terminal):
    terminal.setup()
    terminal.tick(3)
    terminal.command("PRICE 2655.3")
    terminal.tick(4)
    (runner,) = terminal.positions
    assert float(runner[2]) == pytest.approx(2650.1, abs=0.01)
    terminal.engine.stop(flatten=True)
    terminal.tick(4)
    assert terminal.positions == [] and terminal.statuses() == ["closed", "closed"]
    assert terminal.engine.store.one("SELECT COUNT(*) AS n FROM deals")["n"] == 2


def test_ea_lost_journal_does_not_duplicate_orders(terminal):
    terminal.setup()
    terminal.tick()                       # executed, result not yet reported
    assert terminal.opened == 2
    terminal.stop()
    (terminal.dir / "SignalBridge_demo.journal").unlink()
    terminal.offset += 20
    terminal.start()
    terminal.tick(4)
    assert terminal.opened == 2 and terminal.statuses() == ["filled", "filled"]


def test_ea_reports_algo_trading_switched_off(terminal):
    terminal.command("ALGO 0")
    terminal.tick(2)
    assert terminal.engine.gate("demo") == "trading_not_allowed"
    assert terminal.setup()["status"] == "rejected"
    terminal.command("ALGO 1")
    terminal.tick(2)
    assert terminal.engine.gate("demo") is None


def test_ea_timeframe_change_keeps_the_session(terminal):
    terminal.command("ADVANCE 5000")        # new tick count, so a fresh id would differ
    terminal.command("RESTART")            # MT5 keeps globals on a chart change
    terminal.tick(2)
    assert not terminal.engine.store.all(
        "SELECT 1 FROM events WHERE type='second_executor_rejected'")


@pytest.mark.parametrize("damage", [
    lambda raw: raw[:len(raw) // 3],          # power cut halfway through
    lambda raw: b"\x00\xff garbage ||||\r\n" * 5,
    lambda raw: raw + raw,
    lambda raw: b"",
])
def test_ea_damaged_journal_does_not_duplicate_orders(terminal, damage):
    terminal.setup()
    terminal.tick()
    terminal.stop()
    journal = terminal.dir / "SignalBridge_demo.journal"
    journal.write_bytes(damage(journal.read_bytes()))
    terminal.offset += 20
    terminal.start()
    terminal.tick(4)
    assert terminal.opened == 2 and terminal.statuses() == ["filled", "filled"]
