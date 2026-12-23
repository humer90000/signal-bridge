# lot sizing. all numbers come from the broker symbol specs, nothing hardcoded for gold
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import Risk

EPS = 1e-9


@dataclass(frozen=True)
class Spec:
    symbol: str
    bid: float
    ask: float
    tick_size: float
    tick_value: float      # account currency per tick per 1.0 volume (loss side)
    vol_min: float
    vol_step: float
    vol_max: float
    margin_per_lot: float  # account currency for 1.0 volume
    stops_distance: float  # broker minimum SL/TP distance, price units
    digits: int

    def valid(self) -> bool:
        numbers = (self.bid, self.ask, self.tick_size, self.tick_value, self.vol_min,
                   self.vol_step, self.vol_max, self.margin_per_lot, self.stops_distance)
        return (all(math.isfinite(n) for n in numbers) and 0 < self.bid <= self.ask
                and min(self.tick_size, self.tick_value, self.vol_min, self.vol_step,
                        self.margin_per_lot) > 0 and self.vol_max >= self.vol_min
                and self.stops_distance >= 0 and 0 <= self.digits <= 10)


@dataclass(frozen=True)
class Leg:
    volume: float
    sl: float
    tp: float
    target_r: float
    risk_money: float
    margin: float


def loss_money(spec: Spec, distance: float, volume: float) -> float:
    return max(0.0, distance) / spec.tick_size * spec.tick_value * volume


def floor_volume(volume: float, spec: Spec) -> float:
    # always round down
    if volume + EPS < spec.vol_min:
        return 0.0
    # return round(min(spec.vol_min + steps * spec.vol_step, spec.vol_max), 8)   <- old, max could be off step
    volume = min(volume, spec.vol_max)
    steps = math.floor((volume - spec.vol_min) / spec.vol_step + EPS)
    return round(spec.vol_min + steps * spec.vol_step, 8)


def round_price(price: float, spec: Spec) -> float:
    return round(round(price / spec.tick_size) * spec.tick_size, spec.digits)


def size(risk: Risk, spec: Spec, side: str, sl: float, equity: float, free_margin: float,
         used_margin: float, open_risk: float, free_slots: int, max_legs: int) -> tuple[list[Leg], str]:
    # returns (legs, "") or ([], why not)
    if not spec.valid():
        return [], "invalid_instrument_spec"
    if not all(math.isfinite(x) for x in (equity, free_margin, used_margin, open_risk, sl)) or equity <= 0:
        return [], "invalid_account_data"
    entry = spec.ask if side == "buy" else spec.bid
    exit_price = spec.bid if side == "buy" else spec.ask   # MT5 triggers the stop on this side
    direction = 1 if side == "buy" else -1
    sl = round_price(sl, spec)
    distance = (entry - sl) * direction
    if (exit_price - sl) * direction <= max(spec.stops_distance, 0) + EPS or distance <= 0:
        return [], "stop_on_wrong_side_or_too_close"
    if distance + EPS < risk.min_stop_distance:
        return [], "stop_below_minimum"
    if risk.max_stop_distance and distance > risk.max_stop_distance + EPS:
        return [], "stop_above_maximum"
    budget = min(equity * risk.risk_percent / 100,
                 equity * risk.max_open_risk_percent / 100 - open_risk)
    if budget <= EPS:
        return [], "max_open_risk_reached"
    margin_budget = min(equity * risk.max_margin_percent / 100 - used_margin, free_margin)
    slots = min(len(risk.targets_r), free_slots, max_legs)
    if slots < 1:
        return [], "max_positions_reached"
    loss_per_lot = loss_money(spec, distance, 1.0)
    total = min(budget / loss_per_lot, max(margin_budget, 0) / spec.margin_per_lot)
    # try all targets first, then fewer if min lot is in the way
    for count in range(slots, 0, -1):
        volume = floor_volume(total / count, spec)
        if volume <= 0:
            continue
        legs = []
        for target in risk.targets_r[:count]:
            tp = round_price(entry + direction * distance * target, spec)
            if abs(tp - entry) <= spec.stops_distance:
                return [], "target_too_close"
            legs.append(Leg(volume, sl, tp, float(target), loss_money(spec, distance, volume),
                            volume * spec.margin_per_lot))
        return legs, ""
    if margin_budget / spec.margin_per_lot + EPS < spec.vol_min:
        return [], "insufficient_margin"
    return [], "minimum_volume_exceeds_risk"
