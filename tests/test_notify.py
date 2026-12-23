import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from signalbridge.config import Notify
from signalbridge.notify import Notifier


def test_webhook_notification_is_delivered():
    got = []

    class Sink(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=server.handle_request, daemon=True).start()
    Notifier(Notify(webhook_url=f"http://127.0.0.1:{server.server_port}/x"))("filled demo")
    for _ in range(100):
        if got:
            break
        time.sleep(0.02)
    server.server_close()
    assert got[0]["text"] == "filled demo"


def test_broken_notifier_never_blocks_or_leaks_the_url(caplog):
    notify = Notifier(Notify(webhook_url="http://127.0.0.1:1/secret-token"))
    started = time.time()
    for _ in range(500):                      # more than the queue holds
        notify("x")
    assert time.time() - started < 1
    time.sleep(0.3)
    assert "secret-token" not in caplog.text
