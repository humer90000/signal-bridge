# these use real sockets and a real server process
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from conftest import SECRETS, config_dict

from signalbridge.config import parse
from signalbridge.engine import Engine
from signalbridge.server import BridgeServer
from signalbridge.sim import Executor, SimBroker, http_transport
from signalbridge.store import Store

ROOT = Path(__file__).parents[1]
OPEN_ALL_DAY = {"strategy": {"weekdays": [0, 1, 2, 3, 4, 5, 6]}}
ALERT = {"source": "lux", "symbol": "XAUUSD", "action": "buy", "timeframe": 1, "bar_time": 1700000000}


def call(url, data=None, token=None, headers=None):
    head = dict(headers or {})
    if token:
        head["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, data, head, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alerts(url, action="buy"):
    out = []
    bar = int(time.time() // 60) * 60 - 60
    for source, cls in (("lux", "3"), ("swift", "")):
        body = {"secret": SECRETS["webhook_secret"], "source": source, "symbol": "XAUUSD",
                "action": action, "class": cls, "timeframe": "1", "bar_time": bar,
                "price": 2650, "sl": 2645}
        out.append(json.loads(call(url + "/webhook", json.dumps(body).encode())[1]))
    return out


def wait_for_candle():
    # alerts are only accepted in the first 30s of a minute
    if time.time() % 60 > 20:
        time.sleep(60.5 - time.time() % 60)


@pytest.fixture
def server(tmp_path):
    cfg = parse(config_dict(**OPEN_ALL_DAY), tmp_path)
    engine = Engine(cfg, Store(str(tmp_path / "db.sqlite")))
    srv = BridgeServer(engine, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", engine
    srv.shutdown()
    srv.server_close()


def test_security(server):
    url, engine = server
    assert call(url + "/webhook", b'{"secret":"wrong"}')[0] == 401
    assert call(url + "/webhook", b"not json")[0] == 400
    assert call(url + "/webhook", b"[" * 10_000)[0] == 400
    assert call(url + "/webhook", b"x" * 20_000)[0] == 413
    assert call(url + "/webhook", b"\xff\xfe")[0] == 400
    assert engine.store.all("SELECT * FROM events") == []     # anonymous noise is not stored
    assert call(url + "/api/v1/status")[0] == 401
    assert call(url + "/api/v1/status", token=SECRETS["executor_token"])[0] == 401
    assert call(url + "/api/v1/sync", b"x", token=SECRETS["admin_token"])[0] == 401
    assert call(url + "/api/v1/admin/stop", b"", token="nope")[0] == 401
    assert call(url + "/api/v1/sync", b"junk", token=SECRETS["executor_token"])[0] == 400
    assert call(url + "/nothing")[0] == 404
    status, body = call(url + "/api/v1/status", token=SECRETS["admin_token"])
    assert status == 200 and SECRETS["webhook_secret"] not in body
    assert "SignalBridge" in call(url + "/")[1]
    assert call(url + "/health")[0] == 503


def test_stalled_client_does_not_block_others(server):
    url, _ = server
    port = int(url.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port)) as idle:
        idle.sendall(b"POST /webhook HTTP/1.1\r\nContent-Length: 500\r\n\r\n{")
        assert call(url + "/health")[0] == 503


def test_end_to_end_over_http(server, tmp_path):
    url, _ = server
    broker = SimBroker(price=2649.9)
    executor = Executor(broker, "demo", tmp_path / "j.json",
                        http_transport(url, SECRETS["executor_token"]))
    executor.cycle()
    executor.cycle()
    assert call(url + "/health")[0] == 200
    wait_for_candle()
    executor.cycle()
    assert alerts(url)[1]["status"] == "accepted"
    executor.cycle()
    executor.cycle()
    assert broker.opened == 2
    assert call(url + "/api/v1/admin/flatten", b"", token=SECRETS["admin_token"])[0] == 200
    for _ in range(4):
        executor.cycle()
    assert broker.positions == {}


def test_reload_rejects_bad_config_and_keeps_old(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps(config_dict()))
    cfg = parse(config_dict(), tmp_path)
    srv = BridgeServer(Engine(cfg, Store(":memory:")), "127.0.0.1", 0, str(path))
    path.write_text("{broken")
    assert srv.reload() and srv.engine.cfg is cfg
    path.write_text(json.dumps(config_dict(risk={"risk_percent": 0.5})))
    assert srv.reload() == "" and srv.engine.cfg.risk.risk_percent == 0.5
    srv.server_close()


def test_hard_kill_of_the_real_server_process(tmp_path):
    port = free_port()
    data = config_dict(**OPEN_ALL_DAY)
    data["server"]["port"] = port
    config = tmp_path / "config.json"
    config.write_text(json.dumps(data))
    url = f"http://127.0.0.1:{port}"
    env = dict(os.environ, PYTHONPATH=str(ROOT))

    def start():
        process = subprocess.Popen([sys.executable, "-m", "signalbridge", "serve", "-c", str(config)],
                                   env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                call(url + "/health")
                return process
            except OSError:
                time.sleep(0.05)
        process.kill()
        raise AssertionError("server did not start")

    broker = SimBroker(price=2649.9)
    executor = Executor(broker, "demo", tmp_path / "j.json",
                        http_transport(url, SECRETS["executor_token"], timeout=2))
    process = start()
    try:
        wait_for_candle()
        executor.cycle()
        executor.cycle()
        assert alerts(url)[1]["status"] == "accepted"
        executor.cycle()                 # orders filled, results not yet reported
        process.kill()
        process.wait()
        with pytest.raises(OSError):
            executor.cycle()
        process = start()
        for _ in range(3):
            executor.cycle()
        status = json.loads(call(url + "/api/v1/status", token=SECRETS["admin_token"])[1])
        assert [o["status"] for o in status["orders"]] == ["filled", "filled"]
        assert broker.opened == 2
        assert [r["status"] for r in alerts(url)] == ["duplicate", "duplicate"]
    finally:
        process.kill()
        process.wait()


def test_socket_is_reused_between_polls(server):
    # mt5 reuses the connection, a server that closes it breaks every other poll
    url, _ = server
    conn = http.client.HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=5)
    conn.request("GET", "/")
    first = conn.getresponse()
    first.read()
    sock = conn.sock
    assert first.version == 11 and sock is not None
    conn.request("GET", "/")
    second = conn.getresponse()
    second.read()
    assert second.status == 200 and conn.sock is sock
    # after an error we hang up, the body might not have been read
    conn.request("POST", "/nope", b"abc")
    third = conn.getresponse()
    third.read()
    assert third.getheader("Connection") == "close"
    conn.close()


@pytest.mark.parametrize("body", [
    '{"secret": "\\ud800"}',
    {**ALERT, "class": "\ud800"},
    {**ALERT, "source": "a\nb"},
    {**ALERT, "timeframe": "9" * 5000},
    {**ALERT, "bar_time": 10 ** 400},
    {**ALERT, "price": 10 ** 400},
    '{"price": ' + "9" * 6000 + "}",
])
def test_junk_alert_is_a_400(server, body):
    url, _ = server
    if isinstance(body, dict):
        body = json.dumps({"secret": SECRETS["webhook_secret"], **body})
    assert call(url + "/webhook", body.encode())[0] == 400


def test_burst_of_alerts_is_not_dropped(server):
    url, _ = server
    body = json.dumps({"secret": SECRETS["webhook_secret"], **ALERT}).encode()
    codes: list[object] = []

    def post():
        try:
            codes.append(call(url + "/webhook", body)[0])
        except OSError as exc:
            codes.append(type(exc).__name__)

    threads = [threading.Thread(target=post) for _ in range(120)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == [200] * 120


@pytest.mark.parametrize("answer", [b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\nOK|1\n", b"HTT", b""])
def test_simulator_survives_a_cut_reply(answer):
    listener = socket.create_server(("127.0.0.1", 0))

    def reply_badly():
        conn, _ = listener.accept()
        conn.recv(65536)
        conn.sendall(answer)
        conn.close()

    threading.Thread(target=reply_badly, daemon=True).start()
    with listener, pytest.raises(OSError):
        http_transport(f"http://127.0.0.1:{listener.getsockname()[1]}", "x")("body")
