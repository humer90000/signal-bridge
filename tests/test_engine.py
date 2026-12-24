import pytest
from conftest import NOW, World, reason

from signalbridge.sim import SimBroker


def open_positions(w):
    return list(w.broker.positions.values())


def test_happy_path(world):
    assert world.setup()["status"] == "accepted"
    world.cycle(2)
    assert world.statuses() == ["filled", "filled"] and world.broker.opened == 2
    assert all(p["sl"] and p["tp"] for p in open_positions(world))     # broker-side protection
    order = world.orders()[0]
    assert order["spread"] == pytest.approx(0.2) and order["slippage"] == pytest.approx(0)


def test_one_indicator_is_not_enough(world):
    assert reason(world.alert("lux", cls="3")) == "waiting_for:swift"


def test_wrong_class_and_disagreement(world):
    world.alert("lux", cls="1")
    assert reason(world.alert("swift")) == "waiting_for:lux"
    world.clock.now += 60
    world.alert("lux", "sell", "4")
    assert reason(world.alert("swift", "buy")) == "disagreement:lux"


def test_confirmation_window(world):
    world.alert("lux", cls="3")
    world.clock.now += 120
    world.cycle()
    assert world.alert("swift")["status"] == "accepted"      # 3rd candle: still inside


def test_confirmation_outside_window(world):
    world.alert("lux", cls="3")
    world.clock.now += 180
    world.cycle()
    assert reason(world.alert("swift")) == "waiting_for:lux"


def test_newer_opposite_signal_cancels_confirmation(world):
    world.alert("lux", "buy", "3", offset=0)
    world.clock.now += 60
    world.alert("lux", "sell", "3")
    assert reason(world.alert("swift", "buy")) == "disagreement:lux"


def test_duplicate_alert_is_ignored(world):
    world.setup()
    assert world.alert("swift")["status"] == "duplicate"
    world.cycle(3)
    assert world.broker.opened == 2


def test_late_and_intrabar_alerts(world):
    bar = int(world.clock.now // 60) * 60
    assert reason(world.alert("lux", cls="3", bar_time=bar)) == "candle_not_closed"
    assert reason(world.alert("lux", cls="3", bar_time=bar - 300)) == "stale_signal"
    assert world.store.all("SELECT * FROM signals") == []    # the real one is not deduplicated away


@pytest.mark.parametrize("over,why", [
    ({"risk": {"max_spread": 0.1}}, "spread_too_wide"),
    ({"risk": {"max_deviation": 0.05}}, "price_moved_too_far"),
    ({"strategy": {"allow_long": False}}, "long_disabled"),
    ({"strategy": {"sessions": ["12:00-13:00"]}}, "outside_session"),
    ({"strategy": {"blocked_zones": [{"low": 2649, "high": 2652, "block": "buy"}]}},
     "blocked_price_zone"),
    ({"strategy": {"htf_timeframe": 15}}, "htf_bias_unavailable"),
])
def test_filters_block_entry(make_world, over, why):
    w = make_world(**over)
    assert reason(w.setup()) == why and w.orders() == []


def test_higher_timeframe_bias(make_world):
    w = make_world(strategy={"htf_timeframe": 15})
    w.alert("trend", "sell", kind="bias", timeframe="15", bar_time=NOW - 5 - 900)
    assert reason(w.setup()) == "htf_bias_against"
    w.clock.now += 60
    w.alert("trend", "buy", kind="bias", timeframe="15", bar_time=NOW - 5 - 900)
    w.cycle()
    assert w.setup()["status"] == "accepted"


def test_missing_stop_loss_rejects(world):
    assert reason(world.setup(sl=None)) == "stop_loss_missing"


def test_stop_distance_is_anchored_to_broker_price(world):
    world.setup(price=2600.0, sl=2595.0)      # chart feed 50 away from the broker feed
    assert world.orders()[0]["sl"] == pytest.approx(2645.2)


def test_cooldown_and_conflicts(make_world):
    w = make_world(strategy={"cooldown_sec": 600})
    w.setup()
    w.cycle(2)
    w.clock.now += 60
    w.cycle()
    assert reason(w.setup()) == "cooldown"
    w.cfg.strategies[0].cooldown_sec = 0
    w.clock.now += 180
    w.cycle()
    assert reason(w.setup("sell")) == "conflicting_position"
    w.clock.now += 180
    w.cycle()
    assert reason(w.setup("buy")) == "duplicate_position"


def test_pending_orders_count_as_exposure(make_world):
    # two setups before the EA polls
    w = make_world(executor_timeout_sec=600, command_ttl_sec=600)
    w.setup()
    w.clock.now += 180
    assert reason(w.setup()) == "duplicate_position"


def test_netting_account_uses_one_leg(tmp_path):
    broker = SimBroker()
    broker.hedging = False
    w = World(tmp_path, broker)
    w.cycle(2)
    w.setup()
    assert len(w.orders()) == 1


def test_no_executor_means_no_trade(tmp_path):
    w = World(tmp_path)
    assert reason(w.setup()) == "executor_offline"


def test_executor_silent_too_long(world):
    world.clock.now += 60
    assert reason(world.setup()) == "executor_offline"
    world.engine.watchdog()
    world.cycle()
    assert any("executor_offline" in n for n in world.notes)
    assert any("executor_reconnected" in n for n in world.notes)


def test_broker_disconnected(world):
    world.broker.connected = False
    world.cycle()
    assert reason(world.setup()) == "broker_disconnected"


@pytest.mark.parametrize("fault", ["request", "reply", "truncate"])
def test_network_fault_during_delivery_executes_exactly_once(world, fault):
    world.setup()
    world.fault = fault
    world.cycle(3)
    assert world.broker.opened == 0
    world.fault = ""
    world.cycle(3)
    assert world.broker.opened == 2 and world.statuses() == ["filled", "filled"]


@pytest.mark.parametrize("fault", ["request", "reply"])
def test_result_lost_after_execution(world, fault):
    world.setup()
    world.cycle()                      # executes
    world.fault = fault
    world.cycle(5)
    world.fault = ""
    world.cycle(3)
    assert world.broker.opened == 2 and world.statuses() == ["filled", "filled"]


@pytest.mark.parametrize("fault", ["request", "reply"])
def test_long_outage_never_sends_a_stale_order(world, fault):
    world.setup()
    world.fault = fault
    world.cycle()
    world.clock.now += 120
    world.fault = ""
    world.cycle(3)
    assert world.broker.opened == 0 and world.statuses() == ["expired", "expired"]


def test_undelivered_order_expires_without_executor(world):
    world.setup()
    world.clock.now += 60
    world.engine.watchdog()
    assert world.statuses() == ["expired", "expired"]


@pytest.mark.parametrize("moment,opened", [("before_send", 0), ("after_send", 1)])
def test_executor_crash_never_duplicates(world, moment, opened):
    world.setup()
    setattr(world.executor, "crash_" + moment, True)
    with pytest.raises(RuntimeError):
        world.executor.cycle()
    world.boot_executor()                      # terminal restarted, journal reloaded
    world.clock.now += world.cfg.executor_timeout_sec + 10
    world.cycle(5)
    # The first leg was in flight during the crash; the second expired while we were down.
    assert world.broker.opened == opened
    assert sorted(world.statuses()) == sorted(["failed" if not opened else "filled", "expired"])


def test_server_restart_keeps_state_and_waits_for_fresh_data(world):
    world.setup()
    world.cycle(3)
    world.store.close()
    world.boot_server()
    world.clock.now += 180
    assert reason(world.setup()) == "executor_offline"   # nothing trades on remembered data
    world.clock.now += 180
    world.cycle(3)
    assert reason(world.setup()) == "duplicate_position"
    assert world.broker.opened == 2


def test_server_restart_between_delivery_and_result(world):
    world.setup()
    world.cycle()
    world.store.close()
    world.boot_server()
    world.cycle(3)
    assert world.statuses() == ["filled", "filled"] and world.broker.opened == 2


def test_crash_then_stop_loss_before_restart(world):
    # filled, terminal died, sl hit before it came back
    world.setup()
    world.executor.crash_after_send = True
    with pytest.raises(RuntimeError):
        world.executor.cycle()
    world.broker.move(2640.0)
    world.boot_executor()
    world.clock.now += 60
    world.cycle(5)
    assert sorted(world.statuses()) == ["closed", "expired"] and world.broker.opened == 1


def test_stop_loss_hit_while_offline(world):
    world.setup()
    world.cycle(3)
    world.fault = "request"
    world.broker.move(2640.0)                 # broker-side SL does its job
    world.cycle(3)
    assert world.broker.positions == {}
    world.fault = ""
    world.cycle(3)
    assert world.statuses() == ["closed", "closed"]
    assert world.store.one("SELECT COUNT(*) AS n FROM deals")["n"] == 2


def test_disconnected_terminal_does_not_mark_positions_closed(world):
    world.setup()
    world.cycle(3)
    saved, world.broker.positions = world.broker.positions, {}
    world.broker.connected = False
    world.cycle(5)
    assert world.statuses() == ["filled", "filled"]
    world.broker.connected, world.broker.positions = True, saved
    world.cycle()
    assert world.statuses() == ["filled", "filled"]


def test_second_executor_is_refused(world):
    from signalbridge.engine import Conflict
    from signalbridge.protocol import parse_snapshot
    body = world.executor.snapshot().replace(world.executor.instance, "intruder")
    with pytest.raises(Conflict):
        world.engine.sync(parse_snapshot(body))
    for _ in range(50):
        world.clock.now += 0.1
        with pytest.raises(Conflict):
            world.engine.sync(parse_snapshot(body))
    rows = world.store.all("SELECT * FROM events WHERE type='second_executor_rejected'")
    assert len(rows) == 1     # not one per poll


def test_broker_rejection_is_recorded(world):
    world.setup()
    world.broker.reject_next = 10019
    world.cycle(3)
    assert world.statuses() == ["failed", "filled"]
    assert world.orders()[0]["retcode"] == 10019


def test_emergency_stop_and_flatten(world):
    world.setup()
    world.cycle(3)
    world.engine.stop(flatten=True)
    world.broker.connected = False
    world.cycle(2)
    world.broker.connected = True                # close retried until it works
    world.cycle(4)
    assert world.broker.positions == {} and world.statuses() == ["closed", "closed"]
    world.clock.now += 180
    world.cycle()
    assert reason(world.setup()) == "emergency_stop"
    world.engine.resume()
    world.clock.now += 180
    world.cycle()
    assert world.setup()["status"] == "accepted"


def test_stop_cancels_orders_not_yet_executed(world):
    world.setup()
    world.engine.stop(flatten=False)
    world.cycle(3)
    assert world.broker.opened == 0 and world.statuses() == ["cancelled", "cancelled"]


def test_stop_after_delivery_blocks_execution(world):
    world.setup()
    world.fault = "reply"
    world.cycle()
    world.engine.stop(flatten=False)
    world.fault = ""
    world.cycle(3)
    assert world.broker.opened == 0 and world.statuses() == ["expired", "expired"]


def test_daily_loss_limit(make_world):
    w = make_world(risk={"daily_loss_percent": 1, "flatten_on_daily_loss": True,
                         "breakeven_at_r": 0})
    w.setup()
    w.cycle(3)
    w.broker.balance -= 150
    w.cycle(4)
    assert w.broker.positions == {}
    w.clock.now += 180
    w.cycle()
    assert reason(w.setup()) == "daily_loss_limit"
    w.clock.now += 86400
    w.cycle(2)
    assert w.setup()["status"] == "accepted"      # new day, new baseline


def test_unknown_position_blocks_entries(world):
    world.broker.open("someone-else", "XAUUSD", "buy", 0.01, 2600, 2700)
    world.cycle()
    assert reason(world.setup()) == "unrecognised_position"


def test_missing_stop_is_repaired(world):
    world.setup()
    world.cycle(3)
    ticket, p = next(iter(world.broker.positions.items()))
    p["sl"] = 0.0
    world.cycle(3)
    assert world.broker.positions[ticket]["sl"] == pytest.approx(2645.2)


def test_missing_stop_closes_when_price_already_past_it(world):
    world.setup()
    world.cycle(3)
    for p in world.broker.positions.values():
        p["sl"] = 0.0
    world.broker.bid = 2640.0
    world.cycle(3)
    assert world.broker.positions == {}


def test_breakeven_after_first_target(world):
    world.setup()
    world.cycle(3)
    world.broker.move(2655.2)                    # leg 1 takes profit
    world.cycle(4)
    (runner,) = world.broker.positions.values()
    assert runner["sl"] == pytest.approx(runner["open"])
    world.broker.move(2650.0)
    world.cycle(3)
    assert world.broker.positions == {} and world.broker.equity > 10_000


def test_trailing_only_tightens(make_world):
    w = make_world(risk={"targets_r": [3], "breakeven_at_r": 0, "trailing_distance": 2.0})
    w.setup()
    w.cycle(3)
    stops = []
    for price in (2653.0, 2656.0, 2654.5):
        w.broker.move(price)
        w.cycle(3)
        stops.append(next(iter(w.broker.positions.values()))["sl"])
    assert stops == pytest.approx([2651.0, 2654.0, 2654.0])


def test_two_accounts_are_independent(make_world):
    w = make_world(accounts=[{"id": "demo"}, {"id": "other"}])
    results = w.setup()["results"]
    assert "orders" in results[0] and results[1]["reason"] == "executor_offline"


def test_lost_journal_does_not_duplicate_orders(world):
    world.setup()
    world.fault = "reply"
    world.cycle()                  # delivered state stays "pending/sent" on the server
    world.fault = ""
    world.cycle()                  # executed
    (world.tmp / "journal.json").unlink()
    world.boot_executor()
    world.clock.now += 16
    world.cycle(4)
    assert world.broker.opened == 2 and world.statuses() == ["filled", "filled"]


def test_failing_close_is_retried_slowly_and_notified_once(world):
    world.setup()
    world.cycle(3)
    world.broker.close = lambda ticket: False          # e.g. market closed
    world.engine.stop(flatten=True)
    world.notes.clear()
    world.cycle(30)
    assert len(world.orders("CLOSE")) <= 2 * 8
    assert sum("command_failed" in n for n in world.notes) <= 1
    del world.broker.close                             # market opens
    world.cycle(10)
    assert world.broker.positions == {}


def test_concurrent_alerts_create_one_setup(world):
    import threading
    bar = int(world.clock.now // 60) * 60 - 60
    threads = [threading.Thread(target=world.alert, args=(src,),
                                kwargs={"cls": "3" if src == "lux" else "", "bar_time": bar})
               for src in ["lux", "swift"] * 25]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(world.orders()) == 2


def test_position_held_for_months_is_still_reconciled(world):
    world.setup()
    world.cycle(3)
    world.clock.now += 45 * 86400
    world.cycle(2)
    for ticket in list(world.broker.positions):
        world.broker.close(ticket)
    world.cycle(3)
    assert world.statuses() == ["closed", "closed"]


def test_server_clock_stepping_back_does_not_revive_an_order(world):
    world.setup()
    world.clock.now -= 3600      # windows time sync, or someone fixing the clock
    world.cycle(3)
    assert world.broker.opened == 0
    assert all(o["status"] in ("expired", "cancelled") for o in world.orders())


def test_daily_stock_alert_becomes_an_order(tmp_path):
    from signalbridge.models import parse_signal

    w = World(tmp_path, broker=SimBroker(symbol="AAPL", price=345.0), strategy={
        "symbol": "AAPL", "timeframe": 1440, "window_bars": 1, "required": [{"source": "rsiobv"}],
        "max_signal_age_sec": 120})
    w.cycle(2)
    out = w.engine.on_signal(parse_signal({
        "source": "rsiobv", "symbol": "AAPL", "action": "buy", "timeframe": "1D",
        "bar_time": int((w.clock.now - 86400 - 3) * 1000), "price": 345.0, "sl": 337.0}))
    assert out["status"] == "accepted", out
    w.cycle(3)
    assert w.broker.opened == 2
