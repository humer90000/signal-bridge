# telegram / webhook messages. runs in its own thread so a slow api never holds up orders
from __future__ import annotations

import http.client
import json
import logging
import queue
import threading
import urllib.request

from .config import Notify

log = logging.getLogger("signalbridge.notify")


class Notifier:
    def __init__(self, cfg: Notify):
        self.cfg = cfg
        self.queue: queue.Queue[str] = queue.Queue(maxsize=200)
        threading.Thread(target=self._worker, daemon=True).start()

    def __call__(self, text: str) -> None:
        try:
            self.queue.put_nowait(text[:1000])
        except queue.Full:
            log.warning("notification dropped: queue full")

    def _post(self, url: str, payload: dict) -> None:
        request = urllib.request.Request(url, json.dumps(payload).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10):
            pass

    def _worker(self) -> None:
        while True:
            text = self.queue.get()
            try:
                if self.cfg.telegram_token and self.cfg.telegram_chat_id:
                    self._post(f"https://api.telegram.org/bot{self.cfg.telegram_token}/sendMessage",
                               {"chat_id": self.cfg.telegram_chat_id, "text": text})
                if self.cfg.webhook_url:
                    self._post(self.cfg.webhook_url, {"text": text, "content": text})
            except (OSError, ValueError, http.client.HTTPException) as exc:  # never log the URL (token)
                log.warning("notification failed: %s", type(exc).__name__)
