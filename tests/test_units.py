import math
import random

import pytest
from conftest import NOW, config_dict

from signalbridge import rules
from signalbridge.config import ConfigError, Risk, Strategy, load, parse
from signalbridge.models import BadSignal, parse_signal
from signalbridge.protocol import ProtocolError, encode, parse_snapshot
from signalbridge.risk import Spec, floor_volume, size

GOLD = Spec("XAUUSD", 2649.9, 2650.1, 0.01, 1.0, 0.01, 0.01, 50, 13_250, 0, 2)


def run_size(spec=GOLD, side="buy", sl=2645.1, equity=10_000.0, free=10_000.0, used=0.0,
             open_risk=0.0, slots=5, legs=5, **risk):
    return size(Risk(**risk), spec, side, sl, equity, free, used, open_risk, slots, legs)


def test_one_percent_is_split_across_two_targets():
    legs, why = run_size()
    assert why == "" and [leg.volume for leg in legs] == [0.1, 0.1]
    assert sum(leg.risk_money for leg in legs) == pytest.approx(100)
    assert [leg.tp for leg in legs] == [2655.1, 2660.1]


def test_short_is_mirrored():
    legs, _ = run_size(side="sell", sl=2654.9)
    assert [leg.tp for leg in legs] == [2644.9, 2639.9]


def test_minimum_volume_falls_back_to_one_leg_then_rejects():
    big = Spec("XAUUSD_SB", 2649.9, 2650.1, 0.01, 0.1, 1.0, 0.1, 100, 130, 0, 2)
    legs, _ = run_size(big, equity=10_000)       # 100 budget / 50 per lot = 2 lots
    assert [leg.volume for leg in legs] == [1.0, 1.0]
    legs, _ = run_size(big, equity=7_000)        # 1.4 lots: only one leg possible
    assert [leg.volume for leg in legs] == [1.4]
    assert run_size(big, equity=4_000)[1] == "minimum_volume_exceeds_risk"


def test_margin_reduces_or_rejects():
    legs, _ = run_size(max_margin_percent=10)    # 1000 margin -> 0.07 lot total
    assert sum(leg.volume for leg in legs) <= 1000 / 13_250
    assert run_size(free=50)[1] == "insufficient_margin"


@pytest.mark.parametrize("kwargs,why", [
    ({"sl": 2651}, "stop_on_wrong_side_or_too_close"),
    ({"sl": 2650.0}, "stop_on_wrong_side_or_too_close"),      # inside the spread
    ({"open_risk": 200}, "max_open_risk_reached"),
    ({"slots": 0}, "max_positions_reached"),
    ({"equity": 0}, "invalid_account_data"),
    ({"equity": math.nan}, "invalid_account_data"),
    ({"max_stop_distance": 2}, "stop_above_maximum"),
    ({"min_stop_distance": 20}, "stop_below_minimum"),
])
def test_rejections(kwargs, why):
    assert run_size(**kwargs) == ([], why)


def test_bad_spec_is_rejected():
    assert run_size(Spec("X", 1, 1, 0, 1, 0.01, 0.01, 1, 1, 0, 2))[1] == "invalid_instrument_spec"


def test_property_limits_never_exceeded():
    rng = random.Random(7)
    for _ in range(20_000):
        spec = Spec("X", 2649.9, 2650.1, 0.01, rng.choice([0.01, 0.1, 1.0, 0.787]),
                    rng.choice([0.01, 0.1, 1.0]), rng.choice([0.01, 0.1]), rng.choice([5, 100]),
                    rng.choice([130, 1325, 13_250]), 0, 2)
        risk = Risk(risk_percent=rng.uniform(0.1, 2), max_open_risk_percent=2.0,
                    targets_r=[1, 2, 3][: rng.randint(1, 3)], max_margin_percent=rng.uniform(1, 100))
        equity, open_risk = rng.uniform(100, 200_000), rng.uniform(0, 500)
        legs, why = size(risk, spec, "buy", 2650.1 - rng.uniform(0.3, 40), equity, equity, 0,
                         open_risk, 5, 5)
        assert bool(legs) != bool(why)
        if not legs:
            continue
        total = sum(leg.risk_money for leg in legs)
        assert total <= equity * min(risk.risk_percent, 2) / 100 + 1e-6
        assert total + open_risk <= equity * 0.02 + 1e-6
        assert sum(leg.margin for leg in legs) <= equity * risk.max_margin_percent / 100 + 1e-6
        for leg in legs:
            assert spec.vol_min - 1e-9 <= leg.volume <= spec.vol_max + 1e-9
            steps = (leg.volume - spec.vol_min) / spec.vol_step
            assert abs(steps - round(steps)) < 1e-6


def test_floor_volume_never_rounds_up():
    spec = Spec("X", 1, 1, 1, 1, 1.0, 0.1, 100, 1, 0, 0)
    assert floor_volume(1.29999, spec) == 1.2 and floor_volume(0.999, spec) == 0


BASE = {"source": "Lux", "symbol": "PEPPERSTONE:XAUUSD", "action": "BUY", "timeframe": "5",
        "bar_time": "2026-09-16T09:55:00Z", "class": 4, "price": "2650.5", "sl": "na"}


def test_parse_signal():
    s = parse_signal(BASE)
    assert (s.source, s.symbol, s.action, s.timeframe, s.signal_class, s.sl) == \
           ("lux", "XAUUSD", "buy", 5, "4", None)
    assert s.close_time == NOW - 5
    assert parse_signal(dict(BASE, bar_time=int(s.bar_time * 1000))).key == s.key


@pytest.mark.parametrize("patch", [
    {"action": "hold"}, {"timeframe": "0"}, {"timeframe": "1S"}, {"bar_time": "yesterday"},
    {"price": "NaN?"}, {"price": -1}, {"sl": "inf"}, {"source": ""}, {"source": None},
    {"symbol": "x" * 100}, {"kind": "other"}, {"bar_time": float("inf")},
])
def test_bad_signals(patch):
    with pytest.raises(BadSignal):
        parse_signal(dict(BASE, **patch))


def test_sessions_including_overnight():
    s = Strategy(timezone="UTC", sessions=["22:00-02:00"], weekdays=[1])   # opens Tuesday night
    assert rules.session_filter(s, NOW - 9 * 3600) is None                 # Wed 01:00
    assert rules.session_filter(s, NOW) == "outside_session"
    assert rules.session_filter(Strategy(timezone="UTC", weekdays=[0]), NOW) == "outside_session"


def test_session_follows_daylight_saving():
    s = Strategy(timezone="Europe/London", sessions=["11:00-12:00"])
    assert rules.session_filter(s, NOW) is None          # 10:00 UTC is 11:00 in London (BST)


@pytest.mark.parametrize("content,expected", [
    ("2026-09-16T10:10:00+00:00,high,CPI\n", "news_blackout"),
    ("2026-09-16T12:00:00Z,high,CPI\n", None),
    ("garbage,high\n", "news_calendar_invalid"),
    ("2026-09-16T12:00:00,high,no timezone\n", "news_calendar_invalid"),
])
def test_news(tmp_path, content, expected):
    path = tmp_path / "news.csv"
    path.write_text(content)
    import os
    os.utime(path, (NOW, NOW))
    cfg = parse(config_dict(news={"file": "news.csv"}), tmp_path)
    assert rules.news_filter(cfg, NOW) == expected


def test_missing_or_stale_news_fails_safe(tmp_path):
    cfg = parse(config_dict(news={"file": "news.csv"}), tmp_path)
    assert rules.news_filter(cfg, NOW) == "news_calendar_missing"
    (tmp_path / "news.csv").write_text("")
    import os
    os.utime(tmp_path / "news.csv", (NOW - 30 * 86400,) * 2)
    assert rules.news_filter(cfg, NOW) == "news_calendar_stale"


@pytest.mark.parametrize("over", [
    {"risk": {"risk_percent": 0}}, {"risk": {"risk_percent": 3, "max_open_risk_percent": 2}},
    {"risk": {"targets_r": []}}, {"risk": {"max_spread": float("nan")}}, {"risk": {"typo": 1}},
    {"risk": {"max_positions": "5"}}, {"risk": {"stop_mode": "distance"}},
    {"strategy": {"timezone": "Mars/Base"}}, {"strategy": {"required": []}},
    {"strategy": {"sessions": ["25:00-26:00"]}}, {"accounts": []}, {"accounts": [{"id": "a|b"}]},
    {"server": {"webhook_secret": "short", "executor_token": "e" * 24, "admin_token": "a" * 24}},
    {"command_ttl_sec": "20"},
])
def test_invalid_config(over):
    with pytest.raises((ConfigError, ValueError)):
        parse(config_dict(**over))


def test_example_config_is_valid_once_secrets_are_set(monkeypatch):
    from pathlib import Path
    path = Path(__file__).parents[1] / "config" / "config.example.json"
    with pytest.raises(ConfigError):          # placeholders must not be accepted
        load(path)
    for name, char in (("WEBHOOK_SECRET", "w"), ("EXECUTOR_TOKEN", "e"), ("ADMIN_TOKEN", "a")):
        monkeypatch.setenv(f"SB_{name}", char * 32)
    cfg = load(path)
    assert cfg.accounts[0].symbols == {"XAUUSD": "XAUUSD_SB"}


SNAP = ["H|demo|i1", "A|1000|1000|1000|0|USD|1|1|1"]


def test_protocol_accepts_complete_message():
    assert parse_snapshot(encode(SNAP)).account.equity == 1000


@pytest.mark.parametrize("body", [
    "", "H|demo|i1\nA|1|1|1|0|USD|1|1|1\n", encode(SNAP)[:-3], "\n".join(SNAP) + "\nE|9\n",
    encode(SNAP + ["P|x|XAUUSD|buy|1|1|1|1|c"]), encode(SNAP + ["P|1|XAUUSD|long|1|1|1|1|c"]),
    encode(SNAP + ["Z|1"]), encode(["H|demo|i1", "A|nan|1|1|0|USD|1|1|1"]), encode([SNAP[0]]),
])
def test_protocol_rejects_damaged_messages(body):
    with pytest.raises(ProtocolError):
        parse_snapshot(body)


def test_protocol_fuzz():
    rng = random.Random(3)
    good = encode(SNAP + ["P|1|XAUUSD|buy|1|1|1|1|c"])
    for _ in range(3000):
        chars = list(good)
        for _ in range(rng.randint(1, 8)):
            chars[rng.randrange(len(chars))] = rng.choice("|\n-.9aEPx \x00")
        try:
            parse_snapshot("".join(chars))
        except ProtocolError:
            pass
