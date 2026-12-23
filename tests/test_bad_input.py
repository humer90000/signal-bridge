# things that once produced a 500 or a traceback. found by throwing junk at it
import sqlite3

import pytest
from conftest import World, config_dict

from signalbridge.config import ConfigError, parse
from signalbridge.protocol import ProtocolError, parse_snapshot


@pytest.mark.parametrize("record", ["P|%s|XAUUSD|buy|0.1|1|1|1|c", "D|%s|1|XAUUSD|1|1|1|0|0|1",
                                    "R|c|DONE|%s|1|1|0|"])
def test_oversized_ticket_from_executor(record):
    lines = ["H|demo|x", "A|1|1|1|0|USD|1|1|1", record % 10 ** 30]
    with pytest.raises(ProtocolError):
        parse_snapshot("\n".join([*lines, f"E|{len(lines)}"]))


@pytest.mark.parametrize("change", [
    {"accounts": 5},
    {"strategies": {}},
    {"accounts": [{"id": "demo", "symbols": {"XAUUSD": {}}}]},
    {"accounts": [{"id": "de\nmo"}]},
    {"accounts": [{"id": "demo", "symbols": {"XAUUSD": "GOLD|x"}}]},
    {"strategy": {"weekdays": ["mon"]}},
    {"strategy": {"window_bars": 10 ** 400}},
    {"strategy": {"symbol": "\ud800"}},
])
def test_junk_config_is_refused(tmp_path, change):
    with pytest.raises(ConfigError):
        parse(config_dict(**change), tmp_path)


def test_disk_error_does_not_leave_a_transaction_open(tmp_path):
    w = World(tmp_path)
    w.cycle(2)
    real = w.store.db

    class FailingCommit:
        def __getattr__(self, name):
            return getattr(real, name)

        def execute(self, sql, *args):
            if sql == "COMMIT":
                raise sqlite3.OperationalError("disk I/O error")
            return real.execute(sql, *args)

    w.store.db = FailingCommit()
    with pytest.raises(sqlite3.OperationalError):
        w.setup()
    assert not real.in_transaction
    w.store.db = real
    w.clock.now += 120
    w.cycle(2)
    assert w.setup()["status"] == "accepted"
    other = sqlite3.connect(tmp_path / "db.sqlite")
    assert other.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 2
    other.close()
