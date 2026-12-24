# usage: python -m signalbridge serve | check | simulate | send
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import ConfigError, load
from .engine import Engine
from .notify import Notifier
from .server import BridgeServer
from .store import Store


def serve(args: argparse.Namespace) -> None:
    cfg = load(args.config)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if args.log:
        handlers.append(RotatingFileHandler(args.log, maxBytes=5_000_000, backupCount=10, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    database = Path(cfg.server.database)
    store = Store(str(database if database.is_absolute() else cfg.base_dir / database))
    engine = Engine(cfg, store, notify=Notifier(cfg.notify))
    server = BridgeServer(engine, cfg.server.host, cfg.server.port, args.config)
    logging.getLogger("signalbridge").info("listening on %s:%s", cfg.server.host, cfg.server.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


def send(args: argparse.Namespace) -> None:
    # fake alert for the candle that just closed, handy for manual testing
    cfg = load(args.config)
    strategy = cfg.strategies[0]
    tf = strategy.timeframe * 60
    bar_time = int(time.time() // tf) * tf - tf
    base = args.url or f"http://127.0.0.1:{cfg.server.port}"
    for need in strategy.required:
        body = {"secret": cfg.server.webhook_secret, "source": need.source,
                "symbol": strategy.symbol, "action": args.action, "timeframe": strategy.timeframe,
                "class": need.classes[0] if need.classes else "", "bar_time": bar_time,
                "price": args.price, "sl": args.price - 5 if args.action == "buy" else args.price + 5}
        request = urllib.request.Request(base + "/webhook", json.dumps(body).encode(),
                                         {"Content-Type": "application/json",
                                          # cloudflare answers 403 to the default Python-urllib one
                                          "User-Agent": "signalbridge"})
        with urllib.request.urlopen(request, timeout=10) as response:
            print(need.source, response.read().decode())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="signalbridge")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "check", "simulate", "send"):
        p = sub.add_parser(name)
        p.add_argument("-c", "--config", default="config/config.json")
        if name == "serve":
            p.add_argument("--log", default="")
        if name in ("simulate", "send"):
            p.add_argument("--url", default="")
            p.add_argument("--price", type=float, default=2650.0)
        if name == "send":
            p.add_argument("--action", choices=["buy", "sell"], default="buy")
        if name == "simulate":
            p.add_argument("--account", default="")
            p.add_argument("--journal", default="sim-journal.json")
            p.add_argument("--cycles", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            serve(args)
        elif args.command == "check":
            load(args.config)
            print("configuration OK")
        elif args.command == "send":
            send(args)
        else:
            from .sim import run
            run(load(args.config), args)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
