# plain text protocol, parsing json in mql5 is not worth the pain.
# last line is E|<line count> - if it doesn't match, throw the whole message away
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .risk import Spec


class ProtocolError(ValueError):
    pass


@dataclass(frozen=True)
class Account:
    equity: float
    balance: float
    free_margin: float
    margin: float
    currency: str
    connected: bool
    trade_allowed: bool
    hedging: bool


@dataclass(frozen=True)
class Position:
    ticket: int
    symbol: str
    side: str
    volume: float
    open_price: float
    sl: float
    tp: float
    comment: str


@dataclass(frozen=True)
class Deal:
    deal: int
    ticket: int
    symbol: str
    volume: float
    price: float
    profit: float
    commission: float
    swap: float
    time: float


@dataclass(frozen=True)
class Result:
    cmd_id: str
    status: str   # DONE | FAILED | EXPIRED | UNKNOWN
    ticket: int
    price: float
    volume: float
    retcode: int
    message: str


@dataclass
class Snapshot:
    account_id: str
    instance: str
    account: Account
    specs: dict[str, Spec] = field(default_factory=dict)
    positions: list[Position] = field(default_factory=list)
    deals: list[Deal] = field(default_factory=list)
    results: list[Result] = field(default_factory=list)


def _f(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def _i(text: str) -> int:
    value = int(text)
    if not -2**63 <= value < 2**63:      # has to fit in sqlite
        raise ValueError("integer out of range")
    return value


def _side(text: str) -> str:
    if text not in ("buy", "sell"):
        raise ValueError("bad side")
    return text


def _bool(text: str) -> bool:
    if text not in ("0", "1"):
        raise ValueError("bad flag")
    return text == "1"


ARITY = {"H": 3, "A": 9, "S": 12, "P": 9, "D": 10, "R": 8, "E": 2}


def parse_snapshot(body: str) -> Snapshot:
    lines = [line.rstrip("\r") for line in body.split("\n") if line.strip()]
    if len(lines) < 3 or not lines[-1].startswith("E|"):
        raise ProtocolError("truncated message")
    if lines[-1] != f"E|{len(lines) - 1}":
        raise ProtocolError("line count mismatch")
    header: list[str] | None = None
    account: Account | None = None
    specs, positions, deals, results = {}, [], [], []
    try:
        for line in lines[:-1]:
            p = line.split("|")
            kind = p[0]
            if kind not in ARITY or len(p) != ARITY[kind]:
                raise ProtocolError(f"bad record: {line[:80]}")
            if kind == "H":
                header = p
            elif kind == "A":
                account = Account(_f(p[1]), _f(p[2]), _f(p[3]), _f(p[4]), p[5],
                                  _bool(p[6]), _bool(p[7]), _bool(p[8]))
            elif kind == "S":
                v = [_f(x) for x in p[2:11]]
                specs[p[1]] = Spec(p[1], v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], _i(p[11]))
            elif kind == "P":
                positions.append(Position(_i(p[1]), p[2], _side(p[3]), _f(p[4]), _f(p[5]),
                                          _f(p[6]), _f(p[7]), p[8]))
            elif kind == "D":
                deals.append(Deal(_i(p[1]), _i(p[2]), p[3], _f(p[4]), _f(p[5]), _f(p[6]),
                                  _f(p[7]), _f(p[8]), _f(p[9])))
            elif kind == "R":
                if p[2] not in ("DONE", "FAILED", "EXPIRED", "UNKNOWN"):
                    raise ProtocolError("bad result status")
                results.append(Result(p[1], p[2], _i(p[3]), _f(p[4]), _f(p[5]), _i(p[6]), p[7][:120]))
    except ProtocolError:
        raise
    except (ValueError, IndexError) as exc:
        raise ProtocolError(f"bad value: {exc}") from exc
    if header is None or account is None:
        raise ProtocolError("missing header or account")
    return Snapshot(header[1], header[2], account, specs, positions, deals, results)


def encode(lines: list[str]) -> str:
    return "\n".join([*lines, f"E|{len(lines)}"]) + "\n"


def num(value: float) -> str:
    return f"{value:.8f}".rstrip("0").rstrip(".") or "0"
