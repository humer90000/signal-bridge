# the main part: takes alerts, decides, and talks to the mt5 side
from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from . import rules
from .config import Account as AccountConfig
from .config import Config, Strategy
from .models import Signal
from .protocol import Position, Result, Snapshot, encode, num
from .risk import Spec, loss_money, round_price, size
from .store import Store

log = logging.getLogger("signalbridge")

UNRESOLVED = ("pending", "sent", "unknown")   # not yet resolved
MAX_SL_REPAIRS = 3
RETRY_DELAY_SEC = 5            # pause before repeating a failed close/modify
NOTIFY_EVERY_SEC = 60
NOISY_EVENTS = ("command_failed", "second_executor_rejected")


class Conflict(Exception):
    pass   # two EAs running with one account id


class Engine:
    def __init__(self, cfg: Config, store: Store, clock: Callable[[], float] = time.time,
                 notify: Callable[[str], None] | None = None):
        self.cfg, self.store, self.clock = cfg, store, clock
        self.notify = notify or (lambda text: None)
        # NOT saved to db on purpose. after a restart we wait for fresh data from mt5
        self.snapshots: dict[str, tuple[float, Snapshot]] = {}
        self._to_send: list[str] = []
        self._offline: set[str] = set()
        self._notified: dict[tuple[str, str], float] = {}
        self._refused: dict[str, float] = {}

    def event(self, level: str, account: str, type_: str, **data: object) -> None:
        self.store.run("INSERT INTO events(time,level,account,type,data) VALUES(?,?,?,?,?)",
                       self.clock(), level, account, type_, json.dumps(data, default=str))
        log.log(logging.getLevelName(level), "%s %s %s", type_, account, data)
        if level in ("WARNING", "ERROR") and type_ != "rejected" or type_ in ("filled", "closed"):
            if type_ in NOISY_EVENTS:       # a closed market must not flood the phone
                if self.clock() - self._notified.get((type_, account), 0) < NOTIFY_EVERY_SEC:
                    return
                self._notified[(type_, account)] = self.clock()
            detail = " ".join(f"{k}={v}" for k, v in data.items())
            self._to_send.append(f"[{level}] {type_} {account} {detail}".strip())

    def _flush(self) -> None:
        while self._to_send:
            self.notify(self._to_send.pop(0))

    def on_signal(self, signal: Signal) -> dict:
        with self.store.tx():
            outcome = self._on_signal(signal)
        self._flush()
        return outcome

    def _on_signal(self, signal: Signal) -> dict:
        now = self.clock()
        matching = [s for s in self.cfg.strategies if s.symbol.upper() == signal.symbol
                    and (signal.kind == "bias" and s.htf_timeframe == signal.timeframe
                         or signal.kind == "entry" and s.timeframe == signal.timeframe
                         and signal.source in [r.source.lower() for r in s.required])]
        if not matching:
            self.event("INFO", "", "rejected", reason="no_matching_strategy", source=signal.source,
                       symbol=signal.symbol, timeframe=signal.timeframe)
            return {"status": "rejected", "reason": "no_matching_strategy"}
        if self.store.one("SELECT 1 FROM signals WHERE key=?", signal.key):
            self.event("INFO", "", "rejected", reason="duplicate_signal", key=signal.key)
            return {"status": "duplicate"}
        # dont store early alerts, otherwise the real one (same candle) gets dropped as duplicate
        if signal.kind == "entry":
            problems = [rules.freshness(s, signal, now) for s in matching]
        else:
            problems = ["candle_not_closed" if now < signal.close_time - rules.FUTURE_TOLERANCE_SEC
                        else None]
        if all(problems):
            self.event("INFO", "", "rejected", reason=problems[0], key=signal.key)
            return {"status": "rejected", "reason": problems[0]}
        self.store.run(
            "INSERT INTO signals(key,received,source,symbol,action,kind,class,timeframe,bar_time,price,sl)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)", signal.key, now, signal.source, signal.symbol,
            signal.action, signal.kind, signal.signal_class, signal.timeframe, signal.bar_time,
            signal.price, signal.sl)
        self.event("INFO", "", "signal", source=signal.source, symbol=signal.symbol,
                   action=signal.action, kind=signal.kind, signal_class=signal.signal_class)
        if signal.kind == "bias":
            return {"status": "stored"}
        outcomes = []
        for strategy, problem in zip(matching, problems):
            if problem:
                outcomes.append({"strategy": strategy.name, "reason": problem})
                continue
            reason, keys = rules.confirmations(self.store, strategy, signal)
            if reason:
                outcomes.append({"strategy": strategy.name, "reason": reason})
                continue
            for key in keys:
                self.store.run("UPDATE signals SET used = used || ? || ',' WHERE key=?",
                               strategy.name, key)
            for account in self.cfg.accounts:
                if account.enabled:
                    outcomes.append(self._enter(strategy, account, signal, keys))
        for o in outcomes:
            if "reason" in o:
                self.event("INFO", o.get("account", ""), "rejected", reason=o["reason"],
                           strategy=o["strategy"], key=signal.key)
        accepted = any("orders" in o for o in outcomes)
        return {"status": "accepted" if accepted else "rejected", "results": outcomes}

    def _day(self, strategy: Strategy) -> str:
        return datetime.fromtimestamp(self.clock(), ZoneInfo(strategy.timezone)).date().isoformat()

    def gate(self, account_id: str) -> str | None:
        # why this account can't open anything right now (None = ok)
        now = self.clock()
        if self.store.get("halted"):
            return "emergency_stop"
        entry = self.snapshots.get(account_id)
        if not entry or now - entry[0] > self.cfg.executor_timeout_sec:
            return "executor_offline"
        snap = entry[1]
        if not snap.account.connected:
            return "broker_disconnected"
        if not snap.account.trade_allowed:
            return "trading_not_allowed"
        if self.store.get(f"daily_block:{account_id}") == self._day(self.cfg.strategies[0]):
            return "daily_loss_limit"
        known_ids, known_tickets = self._known(account_id)
        for p in snap.positions:
            if p.comment not in known_ids and p.ticket not in known_tickets:
                return "unrecognised_position"
            if p.sl <= 0:
                return "unprotected_position"
        return None

    def _known(self, account_id: str) -> tuple[set[str], set[int]]:
        rows = self.store.all("SELECT id, ticket FROM orders WHERE account=? AND type='OPEN'", account_id)
        return {r["id"] for r in rows}, {r["ticket"] for r in rows if r["ticket"]}

    def _exposure(self, account_id: str, snap: Snapshot) -> tuple[list[dict], list[Position]]:
        # orders still in flight count as positions too, or we double up
        visible = {p.comment for p in snap.positions}
        visible_tickets = {p.ticket for p in snap.positions}
        rows = self.store.all(
            "SELECT * FROM orders WHERE account=? AND type='OPEN' AND status IN"
            " ('pending','sent','unknown','filled')", account_id)
        hidden = [r for r in rows if r["id"] not in visible and r["ticket"] not in visible_tickets]
        return hidden, snap.positions

    def _enter(self, strategy: Strategy, account: AccountConfig, signal: Signal,
               keys: list[str]) -> dict:
        def skip(reason: str) -> dict:
            return {"strategy": strategy.name, "account": account.id, "reason": reason}

        now, risk = self.clock(), self.cfg.risk
        if signal.action == "buy" and not strategy.allow_long:
            return skip("long_disabled")
        if signal.action == "sell" and not strategy.allow_short:
            return skip("short_disabled")
        for check in (rules.session_filter(strategy, now), rules.news_filter(self.cfg, now),
                      rules.htf_filter(self.store, strategy, signal, now), self.gate(account.id)):
            if check:
                return skip(check)
        snap = self.snapshots[account.id][1]
        symbol = account.symbols.get(strategy.symbol, strategy.symbol)
        spec = snap.specs.get(symbol)
        if spec is None or not spec.valid():
            return skip("instrument_spec_unavailable")
        side = signal.action
        direction = 1 if side == "buy" else -1
        entry = spec.ask if side == "buy" else spec.bid
        if risk.max_spread and spec.ask - spec.bid > risk.max_spread + 1e-9:
            return skip("spread_too_wide")
        if risk.max_deviation and signal.price and (entry - signal.price) * direction > risk.max_deviation:
            return skip("price_moved_too_far")
        zone = rules.zone_filter(strategy, side, entry)
        if zone:
            return skip(zone)
        last = self.store.get(f"last_entry:{account.id}:{strategy.name}", 0)
        if now - last < strategy.cooldown_sec:
            return skip("cooldown")
        hidden, positions = self._exposure(account.id, snap)
        sides = {p.side for p in positions if p.symbol == symbol}
        sides |= {r["side"] for r in hidden if r["symbol"] == symbol}
        if sides:
            return skip("duplicate_position" if sides == {side} else "conflicting_position")

        sl = self._stop_price(signal, keys, entry, direction)
        if isinstance(sl, str):
            return skip(sl)
        open_risk = sum(r["risk_money"] for r in hidden)
        for p in positions:
            pspec = snap.specs.get(p.symbol)
            if pspec is None:
                return skip("instrument_spec_unavailable")
            way = 1 if p.side == "buy" else -1
            open_risk += loss_money(pspec, (p.open_price - p.sl) * way, p.volume)
        pending_margin = sum(r["margin"] for r in hidden if r["status"] != "filled")
        max_legs = len(risk.targets_r) if snap.account.hedging else 1
        legs, reason = size(risk, spec, side, sl, snap.account.equity,
                            snap.account.free_margin - pending_margin,
                            snap.account.margin + pending_margin, open_risk,
                            risk.max_positions - len(positions) - len(hidden), max_legs)
        if reason:
            return skip(reason)
        group = uuid.uuid4().hex[:12]
        ids = []
        for index, leg in enumerate(legs):
            cmd_id = f"sb-{group}-{index}"       # <= 31 chars: MT5 comment limit
            self.store.run(
                "INSERT INTO orders(id,grp,account,type,symbol,side,volume,sl,tp,ref_price,spread,"
                "target_r,risk_money,margin,status,created,expires,updated)"
                " VALUES(?,?,?,'OPEN',?,?,?,?,?,?,?,?,?,?,'pending',?,?,?)",
                cmd_id, group, account.id, symbol, side, leg.volume, leg.sl, leg.tp, entry,
                round(spec.ask - spec.bid, 8), leg.target_r, leg.risk_money, leg.margin, now,
                now + self.cfg.command_ttl_sec, now)
            ids.append(cmd_id)
        self.store.set(f"last_entry:{account.id}:{strategy.name}", now)
        self.event("INFO", account.id, "order_created", strategy=strategy.name, side=side,
                   symbol=symbol, legs=len(legs), volume=legs[0].volume, sl=legs[0].sl,
                   risk=round(sum(leg.risk_money for leg in legs), 2))
        return {"strategy": strategy.name, "account": account.id, "orders": ids}

    def _stop_price(self, signal: Signal, keys: list[str], entry: float, direction: int) -> float | str:
        risk = self.cfg.risk
        if risk.stop_mode == "distance":
            return entry - direction * risk.stop_distance
        candidates = [(signal.price, signal.sl)]
        for key in keys:
            row = self.store.one("SELECT price, sl FROM signals WHERE key=?", key)
            if row:
                candidates.append((row["price"], row["sl"]))
        for price, sl in candidates:
            if sl is None:
                continue
            if price is None:
                return sl
            # TV price and broker price are never the same, so keep the distance not the level
            distance = (price - sl) * direction
            return entry - direction * distance if distance > 0 else "stop_on_wrong_side_or_too_close"
        return "stop_loss_missing"

    def sync(self, snap: Snapshot) -> str:
        with self.store.tx():
            reply = self._sync(snap)
        self._flush()
        # raise only after the commit. raising inside rolled back the event we had just written
        if reply is None:
            raise Conflict()
        return reply

    def _sync(self, snap: Snapshot) -> str | None:
        now, account_id = self.clock(), snap.account_id
        config = self.cfg.account(account_id)
        if config is None:
            raise KeyError(account_id)
        previous = self.snapshots.get(account_id)
        if previous and previous[1].instance != snap.instance \
                and now - previous[0] <= self.cfg.executor_timeout_sec:
            # it polls every second. one row a minute is plenty, the soak run wrote 2500 of them
            if now - self._refused.get(account_id, 0) >= NOTIFY_EVERY_SEC:
                self._refused[account_id] = now
                self.event("ERROR", account_id, "second_executor_rejected", instance=snap.instance)
            return None
        self.snapshots[account_id] = (now, snap)
        if account_id in self._offline:
            self._offline.discard(account_id)
            self.event("WARNING", account_id, "executor_reconnected")
        for result in snap.results:
            self._apply_result(account_id, result)
        for d in snap.deals:
            self.store.run("INSERT OR IGNORE INTO deals VALUES(?,?,?,?,?,?,?,?,?,?)", account_id,
                           d.deal, d.ticket, d.symbol, d.volume, d.price, d.profit, d.commission,
                           d.swap, d.time)
        if snap.account.connected:    # a disconnected terminal may report an empty position list
            self._reconcile(account_id, snap)
            self._daily_loss(account_id, snap)
            self._manage(account_id, snap)
        lines = ["OK|" + num(now)]
        lines += [f"K|{r.cmd_id}" for r in snap.results if r.status != "UNKNOWN"]
        lines += [f"W|{s}" for s in sorted({config.symbols.get(x.symbol, x.symbol)
                                             for x in self.cfg.strategies})]
        lines += self._commands(account_id, snap)
        return encode(lines)

    def _apply_result(self, account_id: str, r: Result) -> None:
        order = self.store.one("SELECT * FROM orders WHERE id=? AND account=?", r.cmd_id, account_id)
        if not order:
            return
        now = self.clock()
        if order["type"] != "OPEN":
            if order["status"] in UNRESOLVED and r.status != "UNKNOWN":
                status = "done" if r.status == "DONE" else "failed"
                self.store.run("UPDATE orders SET status=?, retcode=?, message=?, updated=? WHERE id=?",
                               status, r.retcode, r.message, now, r.cmd_id)
                if status == "failed":
                    self.event("WARNING", account_id, "command_failed", id=r.cmd_id,
                               command=order["type"], retcode=r.retcode, message=r.message)
            return
        if r.status == "DONE":
            if order["status"] in ("filled", "closed"):
                return
            way = 1 if order["side"] == "buy" else -1
            slippage = round((r.price - order["ref_price"]) * way, 8) if r.price > 0 else None
            ratio = r.volume / order["volume"] if r.volume > 0 else 1.0
            self.store.run(
                "UPDATE orders SET status='filled', ticket=?, fill_price=?, slippage=?, volume=?,"
                " risk_money=risk_money*?, margin=margin*?, retcode=?, updated=? WHERE id=?",
                r.ticket, r.price or None, slippage, r.volume or order["volume"], ratio, ratio,
                r.retcode, now, r.cmd_id)
            late = order["status"] in ("failed", "expired")
            self.event("ERROR" if late else "INFO", account_id, "filled", id=r.cmd_id, price=r.price,
                       volume=r.volume, slippage=slippage, late=late)
        elif order["status"] in UNRESOLVED:
            status = {"FAILED": "failed", "EXPIRED": "expired", "UNKNOWN": "unknown"}[r.status]
            if status != order["status"]:
                self.store.run("UPDATE orders SET status=?, retcode=?, message=?, updated=? WHERE id=?",
                               status, r.retcode, r.message, now, r.cmd_id)
                self.event("WARNING", account_id, f"order_{status}", id=r.cmd_id,
                           retcode=r.retcode, message=r.message)

    def _reconcile(self, account_id: str, snap: Snapshot) -> None:
        now = self.clock()
        by_comment = {p.comment: p for p in snap.positions}
        by_ticket = {p.ticket: p for p in snap.positions}
        # open ones have no age limit. with a 30 day cut on everything long trades fell out
        rows = self.store.all("SELECT * FROM orders WHERE account=? AND type='OPEN' AND (status IN"
                              " ('pending','sent','unknown','filled') OR updated > ?)",
                              account_id, now - 30 * 86400)
        for row in rows:
            position = by_ticket.get(row["ticket"]) or by_comment.get(row["id"])
            if position and row["status"] != "filled":
                self.store.run("UPDATE orders SET status='filled', ticket=?, volume=?, fill_price=?,"
                               " updated=? WHERE id=?", position.ticket, position.volume,
                               position.open_price, now, row["id"])
                self.event("WARNING", account_id, "reconciled_position", id=row["id"],
                           previous=row["status"])
            elif position:
                self.store.set(f"missing:{row['id']}", 0)
            elif row["status"] == "filled":
                # mt5 can lag a bit, wait for 2 snapshots before calling it closed
                missing = self.store.get(f"missing:{row['id']}", 0) + 1
                self.store.set(f"missing:{row['id']}", missing)
                if missing >= 2:
                    self.store.run("UPDATE orders SET status='closed', updated=? WHERE id=?",
                                   now, row["id"])
                    pnl = self.store.one(
                        "SELECT COALESCE(SUM(profit+commission+swap),0) AS v FROM deals"
                        " WHERE account=? AND ticket=?", account_id, row["ticket"])
                    self.event("INFO", account_id, "closed", id=row["id"],
                               pnl=round(pnl["v"], 2) if pnl else None)
        known_ids, known_tickets = self._known(account_id)
        for p in snap.positions:
            if p.comment not in known_ids and p.ticket not in known_tickets:
                key = f"orphan:{account_id}:{p.ticket}"
                if not self.store.get(key):
                    self.store.set(key, True)
                    self.event("ERROR", account_id, "unrecognised_position", ticket=p.ticket,
                               symbol=p.symbol)

    def _daily_loss(self, account_id: str, snap: Snapshot) -> None:
        day = self._day(self.cfg.strategies[0])
        baseline = self.store.get(f"day:{account_id}")
        if not baseline or baseline["day"] != day:
            baseline = {"day": day, "equity": snap.account.equity}
            self.store.set(f"day:{account_id}", baseline)
        limit = baseline["equity"] * (1 - self.cfg.risk.daily_loss_percent / 100)
        if snap.account.equity <= limit and self.store.get(f"daily_block:{account_id}") != day:
            self.store.set(f"daily_block:{account_id}", day)
            self.event("ERROR", account_id, "daily_loss_limit", equity=snap.account.equity,
                       day_start=baseline["equity"])

    def _queue(self, account_id: str, type_: str, ticket: int, sl: float = 0, tp: float = 0) -> None:
        if self.store.one("SELECT 1 FROM orders WHERE account=? AND type=? AND ticket=? AND status IN"
                          " ('pending','sent','unknown')", account_id, type_, ticket):
            return
        now = self.clock()
        if self.store.one("SELECT 1 FROM orders WHERE account=? AND type=? AND ticket=? AND"
                          " status='failed' AND updated > ?", account_id, type_, ticket,
                          now - RETRY_DELAY_SEC):
            return
        self.store.run(
            "INSERT INTO orders(id,account,type,ticket,sl,tp,status,created,expires,updated,risk_money,margin)"
            " VALUES(?,?,?,?,?,?,'pending',?,?,?,0,0)", f"sb-{uuid.uuid4().hex[:14]}", account_id, type_,
            ticket, sl, tp, now, now + self.cfg.command_ttl_sec, now)

    def _manage(self, account_id: str, snap: Snapshot) -> None:
        risk = self.cfg.risk
        day = self._day(self.cfg.strategies[0])
        halted = self.store.get("halted") or {}
        daily = (risk.flatten_on_daily_loss
                 and self.store.get(f"daily_block:{account_id}") == day)
        for p in snap.positions:
            if halted.get("flatten") or daily:
                self._queue(account_id, "CLOSE", p.ticket)
                continue
            order = self.store.one("SELECT * FROM orders WHERE account=? AND type='OPEN' AND ticket=?",
                                   account_id, p.ticket)
            spec = snap.specs.get(p.symbol)
            if not order or not spec:
                continue
            way = 1 if p.side == "buy" else -1
            price = spec.bid if p.side == "buy" else spec.ask
            if p.sl <= 0:     # repair a missing protective stop, close if that keeps failing
                failed = self.store.one("SELECT COUNT(*) AS n FROM orders WHERE account=? AND ticket=?"
                                        " AND type='MODIFY' AND status='failed'", account_id, p.ticket)
                if (price - order["sl"]) * way <= spec.stops_distance or \
                        failed and failed["n"] >= MAX_SL_REPAIRS:
                    self._queue(account_id, "CLOSE", p.ticket)
                else:
                    self._queue(account_id, "MODIFY", p.ticket, order["sl"], order["tp"])
                continue
            better = self._improved_stop(p, order, spec, price, way)
            if better is not None:
                self._queue(account_id, "MODIFY", p.ticket, better, p.tp)

    def _improved_stop(self, p: Position, order: dict, spec: Spec, price: float, way: int) -> float | None:
        risk = self.cfg.risk
        initial = (p.open_price - order["sl"]) * way
        gain = (price - p.open_price) * way
        candidates = []
        if risk.breakeven_at_r and initial > 0 and gain >= risk.breakeven_at_r * initial:
            candidates.append(p.open_price + way * risk.breakeven_offset)
        if risk.trailing_distance and gain > risk.trailing_distance:
            candidates.append(price - way * risk.trailing_distance)
        if not candidates:
            return None
        best = round_price(max(candidates, key=lambda c: c * way), spec)
        if (best - p.sl) * way < spec.tick_size - 1e-9:      # only ever tighten
            return None
        if (price - best) * way <= spec.stops_distance:
            return None
        return best

    def _commands(self, account_id: str, snap: Snapshot) -> list[str]:
        now = self.clock()
        lines = []
        block = self.gate(account_id)
        rows = self.store.all("SELECT * FROM orders WHERE account=? AND status IN"
                              " ('pending','sent','unknown') ORDER BY created, id", account_id)
        for row in rows:
            # created in the future means the server clock was stepped back. age unknown, don't send it
            expired = now >= row["expires"] or now < row["created"] - rules.FUTURE_TOLERANCE_SEC
            if row["status"] == "pending":
                # EA never saw it, safe to drop
                cancel = "expired" if expired else None
                # if row["type"] == "OPEN" and block in ("emergency_stop", "daily_loss_limit", "broker_disconnected", "trading_not_allowed"):
                if row["type"] == "OPEN" and block:    # any block now
                    cancel = "cancelled"
                if cancel:
                    self.store.run("UPDATE orders SET status=?, message=?, updated=? WHERE id=?",
                                   cancel, block or "", now, row["id"])
                    self.event("WARNING", account_id, f"order_{cancel}", id=row["id"], reason=block)
                    continue
                self.store.run("UPDATE orders SET status='sent', updated=? WHERE id=?", now, row["id"])
            # keep re-sending until the EA answers. ttl 0 means "just tell me what happened"
            ttl = 0 if expired else int((row["expires"] - now) * 1000)
            if row["type"] == "OPEN":
                if self.store.get("halted"):
                    ttl = 0
                deviation = self.cfg.risk.max_deviation
                lines.append("|".join(["C", row["id"], "OPEN", row["symbol"], row["side"],
                                       num(row["volume"]), num(row["sl"]), num(row["tp"]), str(ttl),
                                       num(deviation), num(row["ref_price"])]))
            elif row["type"] == "CLOSE":
                lines.append(f"C|{row['id']}|CLOSE|{row['ticket']}|{ttl}")
            else:
                lines.append(f"C|{row['id']}|MODIFY|{row['ticket']}|{num(row['sl'])}|{num(row['tp'])}|{ttl}")
        return lines

    def stop(self, flatten: bool) -> None:
        with self.store.tx():
            self.store.set("halted", {"flatten": flatten, "time": self.clock()})
            self.event("ERROR", "", "emergency_stop", flatten=flatten)
        self._flush()

    def resume(self) -> None:
        with self.store.tx():
            self.store.set("halted", None)
            self.event("WARNING", "", "resumed")
        self._flush()

    def watchdog(self) -> None:
        with self.store.tx():
            now = self.clock()
            for account_id, (seen, _) in list(self.snapshots.items()):
                if now - seen > self.cfg.executor_timeout_sec and account_id not in self._offline:
                    self._offline.add(account_id)
                    self.event("ERROR", account_id, "executor_offline", silent_sec=int(now - seen))
            for row in self.store.all("SELECT id, account FROM orders WHERE status='pending'"
                                      " AND expires<=?", now):
                self.store.run("UPDATE orders SET status='expired', updated=? WHERE id=?", now, row["id"])
                self.event("WARNING", row["account"], "order_expired", id=row["id"], reason="not_delivered")
            self.store.run("DELETE FROM events WHERE level='INFO' AND time < ?", now - 90 * 86400)
        self._flush()

    def status(self) -> dict:
        now = self.clock()
        accounts = []
        for account in self.cfg.accounts:
            entry = self.snapshots.get(account.id)
            item: dict = {"id": account.id, "enabled": account.enabled, "block": self.gate(account.id)}
            if entry:
                snap = entry[1]
                item.update(last_seen_sec=round(now - entry[0], 1), equity=snap.account.equity,
                            currency=snap.account.currency, positions=[vars(p) for p in snap.positions])
            accounts.append(item)
        return {"halted": self.store.get("halted"), "accounts": accounts,
                "orders": self.store.all("SELECT * FROM orders ORDER BY created DESC LIMIT 50"),
                "events": self.store.all("SELECT * FROM events ORDER BY id DESC LIMIT 100")}
