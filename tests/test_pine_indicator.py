# the daily RSI + OBV indicator, run for real through pinets and compared with reference.py
#   cd tests/pine_harness && npm install --no-save pinets@0.13.2
import json
import math
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import config_dict

from signalbridge import rules
from signalbridge.config import parse
from signalbridge.models import parse_signal

HARNESS = Path(__file__).parent / "pine_harness"
SCRIPT = str(Path(__file__).parents[1] / "pine" / "rsi_obv_divergence.pine")
sys.path.insert(0, str(HARNESS))
from reference import signals

DAY = 86_400_000
BRIDGE_ON = ['input.bool(false, "Send JSON', 'input.bool(true, "Send JSON']
SINGLES_ON = ['input.bool(false, "Also mark', 'input.bool(true, "Also mark']

pytestmark = pytest.mark.skipif(
    not shutil.which("node") or not (HARNESS / "node_modules" / "pinets").exists(),
    reason="needs node and pinets, see the top of this file")

def candles(seed, count=600):
    # random walk with slow waves, otherwise there are hardly any divergences
    rng = random.Random(seed)
    price, out = 100.0, []
    for i in range(count):
        opened = price
        price = max(5.0, price + rng.gauss(0, 1.2) + math.sin(i / 17) * 0.6)
        high = max(opened, price) + rng.random()
        low = min(opened, price) - rng.random()
        start = 1_600_000_000_000 + i * DAY + 52_200_000     # 14:30 utc
        out.append({"openTime": start, "closeTime": start + 23_400_000, "open": round(opened, 2),
                    "high": round(high, 2), "low": round(low, 2), "close": round(price, 2),
                    "volume": rng.randrange(1_000, 90_000)})
    return out


def run(*jobs):
    for job in jobs:
        job.setdefault("script", SCRIPT)
    done = subprocess.run(["node", "run.mjs"], cwd=HARNESS, input=json.dumps(jobs), check=False,
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


@pytest.mark.parametrize("settings", [
    {},
    {"left": 1, "right": 1},
    {"left": 10, "right": 6, "max_gap": 120},
    {"rsi_len": 2, "min_gap": 2, "max_gap": 20},
])
def test_same_signals_as_the_reference(settings):
    lines = {"left": 'input.int(5, "Pivot bars to the left"', "right": 'input.int(3, "Pivot bars to the right',
             "rsi_len": 'input.int(14, "RSI length"', "min_gap": 'input.int(5, "Min bars',
             "max_gap": 'input.int(60, "Max bars'}
    replace = [SINGLES_ON]
    for name, value in settings.items():
        start = lines[name]
        replace.append([start, "input.int(" + str(value) + start[start.index(","):]])
    data = [candles(seed) for seed in range(12)]
    results = run(*[{"bars": d, "replace": replace} for d in data])
    total = 0
    for bars, got in zip(data, results):
        want = signals(bars, **settings)
        for name, hits in want.items():
            assert got[name] == hits, name
        total += len(want["buy"]) + len(want["sell"])
    assert total > 20     # make sure the test is testing something


def test_signals_do_not_move_when_new_candles_arrive():
    bars = candles(3)
    cuts = list(range(100, len(bars), 23))
    *parts, full = run(*[{"bars": bars[:n]} for n in cuts], {"bars": bars})
    for n, part in zip(cuts, parts):
        for side in ("buy", "sell"):
            assert part[side] == [i for i in full[side] if i < n], n


def test_bridge_accepts_the_daily_alert(tmp_path):
    data = [candles(seed) for seed in range(8)]
    results = run(*[{"bars": d, "replace": [BRIDGE_ON]} for d in data])
    strategy = parse(config_dict(), tmp_path).strategies[0]
    strategy.timeframe, strategy.max_signal_age_sec = 1440, 120
    checked = 0
    for bars, got in zip(data, results):
        assert [a["bar"] for a in got["alerts"]] == sorted(got["buy"] + got["sell"])
        for alert in got["alerts"]:
            signal = parse_signal(json.loads(alert["text"]))
            closed_at = bars[alert["bar"]]["closeTime"] / 1000
            # a 6.5 hour session: with the candle open time this came out as "candle_not_closed"
            assert rules.freshness(strategy, signal, closed_at + 2) is None
            stop_is_below = signal.sl < signal.price
            assert stop_is_below == (signal.action == "buy")
            checked += 1
    assert checked > 10


def test_quiet_without_the_bridge_switch():
    (got,) = run({"bars": candles(1)})
    assert got["buy"] + got["sell"] and not got["alerts"]


def test_awkward_data():
    flat = [{**c, "open": 50, "high": 50, "low": 50, "close": 50, "volume": 0} for c in candles(1, 200)]
    no_volume = [{**c, "volume": 0} for c in candles(2)]
    huge = [{**c, "volume": c["volume"] * 10**9} for c in candles(2)]
    results = run({"bars": flat}, {"bars": candles(1, 10)}, {"bars": no_volume}, {"bars": huge},
                  {"bars": candles(2)})
    for got in results[:3]:     # no movement, too short, or OBV flat: nothing to confirm
        assert not got["buy"] and not got["sell"]
    assert results[3]["buy"] == results[4]["buy"] and results[3]["sell"] == results[4]["sell"]
