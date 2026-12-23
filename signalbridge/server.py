# http stuff. no framework, stdlib is enough. run it behind a proxy for https
from __future__ import annotations

import hmac
import json
import logging
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__
from .config import ConfigError, load
from .engine import Conflict, Engine
from .models import BadSignal, parse_signal
from .protocol import ProtocolError, parse_snapshot

log = logging.getLogger("signalbridge.http")
MAX_WEBHOOK = 16 * 1024
MAX_SYNC = 2 * 1024 * 1024
DASHBOARD = Path(__file__).with_name("dashboard.html")


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    server_version = "SignalBridge/" + __version__
    sys_version = ""
    # was HTTP/1.0 (the default). mt5 keeps the socket and reuses it, so every second
    # poll died with 1003 / 5203 on a real terminal. keep-alive fixes it
    protocol_version = "HTTP/1.1"
    # timeout = 10
    timeout = 65                      # drops stalled clients, longer than the EA max backoff

    def log_message(self, format: str, *args: object) -> None:
        log.debug(format, *args)

    def _send(self, code: int, body: object, content_type: str = "application/json") -> None:
        data = (body if isinstance(body, str) else json.dumps(body, default=str)).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if code >= 400:      # body may be unread, don't reuse this socket
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit: int) -> str | None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send(411, {"error": "length required"})
            return None
        if not 0 <= length <= limit:
            self._send(413, {"error": "body too large"})
            return None
        raw = self.rfile.read(length)
        if len(raw) != length:
            self._send(400, {"error": "incomplete body"})
            return None
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            self._send(400, {"error": "not utf-8"})
            return None

    def _bearer(self, expected: str) -> bool:
        if _same(self.headers.get("Authorization", ""), "Bearer " + expected):
            return True
        self._send(401, {"error": "unauthorised"})
        return False

    def do_GET(self) -> None:
        self._safe(self._get)

    def do_POST(self) -> None:
        self._safe(self._post)

    def _safe(self, action) -> None:
        try:
            action()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            log.warning("client connection lost")
        except Exception:
            log.exception("request failed")
            try:
                self._send(500, {"error": "internal error"})   # TradingView retries 5xx
            except OSError:
                pass

    def _get(self) -> None:
        engine = self.server.engine
        if self.path == "/health":
            now = engine.clock()
            stale = [a.id for a in engine.cfg.accounts if a.enabled and (
                a.id not in engine.snapshots
                or now - engine.snapshots[a.id][0] > engine.cfg.executor_timeout_sec)]
            self._send(503 if stale else 200, {"ok": not stale, "offline_accounts": len(stale)})
        elif self.path == "/":
            self._send(200, DASHBOARD.read_text(encoding="utf-8"), "text/html")
        elif self.path == "/api/v1/status":
            if self._bearer(engine.cfg.server.admin_token):
                self._send(200, engine.status())
        else:
            self._send(404, {"error": "not found"})

    def _post(self) -> None:
        engine = self.server.engine
        if self.path == "/webhook":
            body = self._body(MAX_WEBHOOK)
            if body is None:
                return
            authorised = False
            try:
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise BadSignal("body must be a JSON object")
                if not _same(str(data.pop("secret", "")), engine.cfg.server.webhook_secret):
                    self._send(401, {"error": "unauthorised"})
                    return
                authorised = True
                signal = parse_signal(data)
            except (ValueError, RecursionError) as exc:   # json, BadSignal, lone surrogates
                if authorised:     # anonymous traffic must not be able to fill the database
                    engine.event("WARNING", "", "bad_webhook", error=str(exc)[:200])
                self._send(400, {"error": str(exc)[:200]})
                return
            self._send(200, engine.on_signal(signal))
        elif self.path == "/api/v1/sync":
            if not self._bearer(engine.cfg.server.executor_token):
                return
            body = self._body(MAX_SYNC)
            if body is None:
                return
            try:
                reply = engine.sync(parse_snapshot(body))
            except ProtocolError as exc:
                self._send(400, {"error": str(exc)})
            except KeyError:
                self._send(404, {"error": "unknown account"})
            except Conflict:
                self._send(409, {"error": "another executor is active for this account"})
            else:
                self._send(200, reply, "text/plain")
        elif self.path.startswith("/api/v1/admin/"):
            if not self._bearer(engine.cfg.server.admin_token):
                return
            action = self.path.rsplit("/", 1)[-1]
            if action == "stop":
                engine.stop(flatten=False)
            elif action == "flatten":
                engine.stop(flatten=True)
            elif action == "resume":
                engine.resume()
            elif action == "reload":
                error = self.server.reload()
                if error:
                    self._send(400, {"error": error})
                    return
            else:
                self._send(404, {"error": "not found"})
                return
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    # default backlog is 5. a burst of 50 alerts lost a quarter of them to connection reset
    request_queue_size = 256
    # windows lets two servers grab the same port if this is on (!)
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, engine: Engine, host: str, port: int, config_path: str | None = None):
        super().__init__((host, port), Handler)
        self.engine, self.config_path = engine, config_path
        self._stop = threading.Event()
        threading.Thread(target=self._watch, daemon=True).start()

    def reload(self) -> str:
        # bad file -> keep the old one
        if not self.config_path:
            return "no config file"
        try:
            cfg = load(self.config_path)
        except ConfigError as exc:
            return str(exc)
        with self.engine.store.lock:
            self.engine.cfg = cfg
            self.engine.event("WARNING", "", "config_reloaded")
        return ""

    def _watch(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.engine.watchdog()
            except Exception:
                log.exception("watchdog failed")

    def server_close(self) -> None:
        self._stop.set()
        super().server_close()
