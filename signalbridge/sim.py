# fake broker + fake EA, talks the same protocol as the real one.
# used for the demo and to break things in tests
from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path

from .config import Config
from .protocol import encode, num


class SimBroker:
    def __init__(self, symbol: str = "XAUUSD", price: float = 2650.0, spread: float = 0.2,
                 equity: float = 10_000.0, tick_size: float = 0.01, tick_value: float = 1.0,
                 vol_min: float = 0.01, vol_step: float = 0.01, vol_max: float = 50.0,
                 margin_per_lot: float = 13_250.0, slippage: float = 0.0, currency: str = "USD"):
        self.symbol, self.bid, self.spread = symbol, price, spread
        self.balance, self.tick_size, self.tick_value = equity, tick_size, tick_value
        self.vol_min, self.vol_step, self.vol_max = vol_min, vol_step, vol_max
        self.margin_per_lot, self.slippage, self.currency = margin_per_lot, slippage, currency
        self.positions: dict[int, dict] = {}
        self.deals: list[dict] = []
        self.entries: dict[str, tuple] = {}   # opening deals by comment, like MT5 history
        self.connected = self.trade_allowed = True
        self.hedging = True
        self.next_ticket = 1000
        self.reject_next = 0      # retcode to reject the next order with
        self.opened = 0           # counts real order placements (duplicate detector)

    @property
    def ask(self) -> float:
        return self.bid + self.spread

    def pnl(self, p: dict) -> float:
        way = 1 if p["side"] == "buy" else -1
        price = self.bid if p["side"] == "buy" else self.ask
        return (price - p["open"]) * way / self.tick_size * self.tick_value * p["volume"]

    @property
    def equity(self) -> float:
        return self.balance + sum(self.pnl(p) for p in self.positions.values())

    def open(self, cmd_id: str, symbol: str, side: str, volume: float, sl: float, tp: float) -> tuple:
        if self.reject_next:
            code, self.reject_next = self.reject_next, 0
            return False, 0, 0.0, 0.0, code, "rejected by broker"
        if not self.connected or not self.trade_allowed or symbol != self.symbol:
            return False, 0, 0.0, 0.0, 10031, "no connection"
        price = self.ask + self.slippage if side == "buy" else self.bid - self.slippage
        self.next_ticket += 1
        self.opened += 1
        self.positions[self.next_ticket] = {"side": side, "volume": volume, "open": price,
                                            "sl": sl, "tp": tp, "comment": cmd_id}
        self.entries[cmd_id] = (self.next_ticket, price, volume)
        return True, self.next_ticket, price, volume, 10009, "done"

    def close(self, ticket: int) -> bool:
        p = self.positions.get(ticket)
        if not p or not self.connected:
            return False
        profit = self.pnl(p)
        self.balance += profit
        del self.positions[ticket]
        self.deals.append({"deal": len(self.deals) + 1, "ticket": ticket, "volume": p["volume"],
                           "price": self.bid if p["side"] == "buy" else self.ask,
                           "profit": profit, "time": time.time()})
        return True

    def move(self, price: float) -> None:
        # sl/tp live at the broker, they fire even with the EA offline
        self.bid = price
        for ticket, p in list(self.positions.items()):
            out = self.bid if p["side"] == "buy" else self.ask
            way = 1 if p["side"] == "buy" else -1
            if p["sl"] and (out - p["sl"]) * way <= 0 or p["tp"] and (out - p["tp"]) * way >= 0:
                self.close(ticket)


class Journal:
    # ids we already handled. written before sending the order!

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.entries: dict[str, dict] = {}
        if self.path.exists():
            self.entries = json.loads(self.path.read_text(encoding="utf-8"))

    def save(self) -> None:
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.entries), encoding="utf-8")
        os.replace(temp, self.path)


class Crash(RuntimeError):
    pass


class Executor:
    def __init__(self, broker: SimBroker, account_id: str, journal: str | Path,
                 transport: Callable[[str], str], clock: Callable[[], float] = time.monotonic):
        self.broker, self.account_id, self.transport, self.clock = broker, account_id, transport, clock
        self.journal = Journal(journal)
        self.instance = uuid.uuid4().hex[:8]
        self.watch: list[str] = []
        self.crash_before_send = self.crash_after_send = False

    def snapshot(self) -> str:
        b = self.broker
        margin = sum(p["volume"] for p in b.positions.values()) * b.margin_per_lot
        lines = [f"H|{self.account_id}|{self.instance}",
                 "|".join(["A", num(b.equity), num(b.balance), num(b.equity - margin), num(margin),
                           b.currency, str(int(b.connected)), str(int(b.trade_allowed)),
                           str(int(b.hedging))])]
        if b.symbol in self.watch:
            lines.append("|".join(["S", b.symbol, num(b.bid), num(b.ask), num(b.tick_size),
                                   num(b.tick_value), num(b.vol_min), num(b.vol_step),
                                   num(b.vol_max), num(b.margin_per_lot), "0", "2"]))
        for t, p in b.positions.items():
            lines.append("|".join(["P", str(t), b.symbol, p["side"], num(p["volume"]), num(p["open"]),
                                   num(p["sl"]), num(p["tp"]), p["comment"]]))
        for d in b.deals[-50:]:
            lines.append("|".join(["D", str(d["deal"]), str(d["ticket"]), b.symbol, num(d["volume"]),
                                   num(d["price"]), num(d["profit"]), "0", "0", num(d["time"])]))
        for cmd_id, e in list(self.journal.entries.items()):
            if e.get("acked"):
                continue
            if e["status"] == "PENDING":
                self._recover(cmd_id, e)
            lines.append("|".join(["R", cmd_id, e["status"], str(e["ticket"]), num(e["price"]),
                                   num(e["volume"]), str(e["retcode"]), e["message"]]))
        return encode(lines)

    def _recover(self, cmd_id: str, entry: dict) -> None:
        # died somewhere around order send. ask the broker, never resend
        if entry.get("kind") != "OPEN":
            entry.update(status="FAILED", message="interrupted")       # safe to re-issue
        elif cmd_id in self.broker.entries:
            # looking at open positions only was not enough, sl could have closed it already
            ticket, price, volume = self.broker.entries[cmd_id]
            entry.update(status="DONE", ticket=ticket, price=price, volume=volume)
        else:
            entry.update(status="FAILED", message="not found after restart")
        self.journal.save()

    def cycle(self) -> None:
        sent_at = self.clock()
        reply = self.transport(self.snapshot())
        lines = [x for x in reply.split("\n") if x]
        if not lines or lines[-1] != f"E|{len(lines) - 1}" or not lines[0].startswith("OK|"):
            raise OSError("truncated reply")
        records = [x.split("|") for x in lines[1:-1]]
        for r in records:
            if r[0] == "K" and r[1] in self.journal.entries:
                self.journal.entries[r[1]]["acked"] = True
        self.watch = [r[1] for r in records if r[0] == "W"]
        for r in records:
            if r[0] == "C":
                self._execute(r, sent_at)
        for cmd_id in [k for k, v in self.journal.entries.items() if v.get("acked")][:-500]:
            del self.journal.entries[cmd_id]
        self.journal.save()

    def _execute(self, r: list[str], sent_at: float) -> None:
        cmd_id, kind = r[1], r[2]
        if cmd_id in self.journal.entries:
            self.journal.entries[cmd_id]["acked"] = False   # server asks again: report again
            return
        entry = {"status": "PENDING", "kind": kind, "ticket": 0, "price": 0, "volume": 0,
                 "retcode": 0, "message": "", "acked": False}
        ttl = int(r[8] if kind == "OPEN" else r[-1])
        if kind == "OPEN" and cmd_id in self.broker.entries:    # journal lost: do not resend
            ticket, price, volume = self.broker.entries[cmd_id]
            entry.update(status="DONE", ticket=ticket, price=price, volume=volume)
            self.journal.entries[cmd_id] = entry
            return
        if ttl <= 0 or (self.clock() - sent_at) * 1000 >= ttl:
            entry.update(status="EXPIRED", message="expired")
            self.journal.entries[cmd_id] = entry
            return
        self.journal.entries[cmd_id] = entry
        self.journal.save()
        if self.crash_before_send:
            raise Crash("before send")
        b = self.broker
        if kind == "OPEN":
            side, volume, sl, tp = r[4], float(r[5]), float(r[6]), float(r[7])
            deviation, ref = float(r[9]), float(r[10])
            now_price = b.ask if side == "buy" else b.bid
            if deviation and (now_price - ref) * (1 if side == "buy" else -1) > deviation:
                entry.update(status="FAILED", message="price moved")
            else:
                ok, ticket, price, filled, code, message = b.open(cmd_id, r[3], side, volume, sl, tp)
                if self.crash_after_send:
                    raise Crash("after send")
                entry.update(status="DONE" if ok else "FAILED", ticket=ticket, price=price,
                             volume=filled, retcode=code, message=message)
        elif kind == "CLOSE":
            ticket = int(r[3])
            ok = ticket not in b.positions or b.close(ticket)
            entry.update(status="DONE" if ok else "FAILED", ticket=ticket)
        elif kind == "MODIFY":
            ticket = int(r[3])
            position = b.positions.get(ticket)
            if position and b.connected:
                position.update(sl=float(r[4]), tp=float(r[5]))
            entry.update(status="DONE" if position and b.connected else "FAILED", ticket=ticket)
        self.journal.save()


def http_transport(url: str, token: str, timeout: float = 5.0) -> Callable[[str], str]:
    def send(body: str) -> str:
        request = urllib.request.Request(url.rstrip("/") + "/api/v1/sync", body.encode(),
                                         {"Authorization": "Bearer " + token,
                                          "Content-Type": "text/plain",
                                          "User-Agent": "signalbridge"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode()
        except http.client.HTTPException as exc:    # cut off reply. not an OSError, killed the loop
            raise OSError(f"bad reply: {type(exc).__name__}") from exc
    return send


def run(cfg: Config, args: argparse.Namespace) -> None:
    account = cfg.account(args.account) if args.account else cfg.accounts[0]
    if account is None:
        raise SystemExit("unknown account")
    signal_symbol = cfg.strategies[0].symbol
    broker = SimBroker(symbol=account.symbols.get(signal_symbol, signal_symbol), price=args.price - 0.1)
    url = args.url or f"http://127.0.0.1:{cfg.server.port}"
    executor = Executor(broker, account.id, args.journal, http_transport(url, cfg.server.executor_token))
    print(f"simulating account '{account.id}' against {url} (Ctrl+C to stop)")
    count, delay, open_before = 0, 1.0, 0
    while not args.cycles or count < args.cycles:
        try:
            broker.move(round(broker.bid + random.uniform(-0.3, 0.3), 2))
            executor.cycle()
            delay = 1.0
        except (OSError, urllib.error.URLError) as exc:
            delay = min(delay * 2, 30.0)
            print(f"connection problem ({exc}); retrying in {delay:.0f}s")
        if len(broker.positions) != open_before:
            open_before = len(broker.positions)
            print(f"open positions: {open_before}, equity {broker.equity:.2f}")
        count += 1
        time.sleep(delay)
