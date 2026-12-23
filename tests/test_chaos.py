# random breakage. whatever happens: no double orders, no position without a stop
import random

import pytest
from conftest import World

from signalbridge.sim import Crash


@pytest.mark.parametrize("seed", range(150))
def test_random_failures(tmp_path, seed):
    rng = random.Random(seed)
    w = World(tmp_path, risk={"breakeven_at_r": rng.choice([0, 1]),
                              "trailing_distance": rng.choice([0, 3])})
    w.cycle(2)
    for _ in range(120):
        roll = rng.random()
        w.fault = rng.choice(["", "", "", "request", "reply", "truncate"])
        if roll < 0.10:
            w.setup(rng.choice(["buy", "sell"]))
        elif roll < 0.13:
            w.store.close()
            w.boot_server()
        elif roll < 0.16:
            w.boot_executor()
        elif roll < 0.19:
            w.executor.crash_after_send = rng.random() < 0.5
            w.executor.crash_before_send = not w.executor.crash_after_send
        elif roll < 0.22:
            w.broker.connected = not w.broker.connected
        elif roll < 0.25:
            w.clock.now += rng.uniform(20, 300)
        elif roll < 0.27:
            w.broker.reject_next = 10019
        w.broker.move(round(w.broker.bid + rng.uniform(-3, 3), 2))
        w.clock.now += rng.choice([1, 2, 60])
        try:
            w.executor.cycle()
        except OSError:
            pass
        except Crash:
            w.boot_executor()

        comments = [p["comment"] for p in w.broker.positions.values()]
        assert len(comments) == len(set(comments)), "duplicate position"
        assert len(comments) <= 2, "more exposure than one setup allows"
        assert all(p["sl"] > 0 for p in w.broker.positions.values()), "unprotected position"
        assert w.broker.opened <= len(w.orders()), "order executed twice"

    # stop breaking things, db has to match the broker now
    w.fault, w.broker.connected = "", True
    w.executor.crash_after_send = w.executor.crash_before_send = False
    w.clock.now += 600
    w.cycle(8, advance=2)
    live = {p["comment"] for p in w.broker.positions.values()}
    for order in w.orders():
        assert order["status"] in ("filled", "closed", "failed", "expired", "cancelled"), dict(order)
        assert (order["status"] == "filled") == (order["id"] in live), dict(order)
    filled_ever = [o for o in w.orders() if o["status"] in ("filled", "closed")]
    assert len(filled_ever) == w.broker.opened
