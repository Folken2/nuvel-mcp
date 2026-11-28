"""Regression guards for what the load test found (each fails without its fix)."""

from __future__ import annotations

import http.client
import json
import statistics
import threading
import time
import urllib.parse
from contextlib import contextmanager

import pytest

from _mcp_http_helpers import TIMEOUT, isolate_env, make_hub, start
from nuvel_mcp.extensions import skills as skills_ext
from nuvel_mcp.http_transport import McpHTTPServer
from nuvel_mcp.server import SkillsMCPServer
from nuvel_mcp.skills_loader import SkillsLoader
from test_mcp_http_modern import headers_for
from test_protocol_modern import modern


@pytest.fixture
def httpd(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    server, thread = start(make_hub(tmp_path / "hub"), no_auth=True)
    yield server
    server.stop()
    thread.join(TIMEOUT)


def test_keep_alive_requests_do_not_wait_for_a_delayed_ack(httpd):
    """With Nagle's algorithm on, each response's body waited ~40 ms for the
    client's delayed ACK on a reused connection."""
    url = urllib.parse.urlsplit(httpd.url)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=TIMEOUT)
    message = modern("tools/list")
    times = []
    for _ in range(12):
        start_ = time.perf_counter()
        conn.request("POST", "/mcp", json.dumps(message), headers_for(message))
        assert conn.getresponse().read()
        times.append(time.perf_counter() - start_)
    conn.close()
    assert statistics.median(times[2:]) < 0.02  # was ~0.044


def test_a_burst_of_new_connections_is_not_reset(httpd):
    """socketserver's listen backlog was 5: a burst overflowed it."""
    assert McpHTTPServer.request_queue_size >= 128
    url = urllib.parse.urlsplit(httpd.url)
    message = modern("tools/list")
    statuses, barrier = [], threading.Barrier(100)

    def one():
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=TIMEOUT)
        barrier.wait()
        try:
            conn.request("POST", "/mcp", json.dumps(message), headers_for(message))
            statuses.append(conn.getresponse().status)
        except OSError as exc:
            statuses.append(type(exc).__name__)
        finally:
            conn.close()

    threads = [threading.Thread(target=one) for _ in range(100)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert statuses.count(200) == 100, {s: statuses.count(s) for s in set(statuses)}


def test_arguments_must_be_an_object(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    server = SkillsMCPServer(SkillsLoader.from_base(make_hub(tmp_path / "hub")))
    response = server.dispatch(modern("tools/call", {"name": "search_skills", "arguments": "roll"}))
    assert response["error"] == {"code": -32602, "message": "Argument 'arguments' must be an object"}


def test_an_expired_entry_is_read_again_by_one_thread(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    ext = skills_ext.SkillsExtension(SkillsLoader.from_base(make_hub(tmp_path / "hub")), lambda: [])
    clock = [1000.0]
    monkeypatch.setattr(skills_ext.time, "monotonic", lambda: clock[0])
    calls, gate = [], threading.Event()

    def slow():
        calls.append(1)
        gate.wait(TIMEOUT)
        return len(calls)

    assert ext._cached(("k",), lambda: "first") == "first"
    clock[0] += skills_ext.HUB_CACHE_S + 1  # expired
    results = []
    refresher = threading.Thread(target=lambda: results.append(ext._cached(("k",), slow)))
    refresher.start()
    while not calls:
        time.sleep(0.001)
    # While one thread reads the hub again, the others keep the previous value.
    assert [ext._cached(("k",), slow) for _ in range(20)] == ["first"] * 20
    gate.set()
    refresher.join(TIMEOUT)
    assert calls == [1] and results == [1]


class _FakeConn:
    def __init__(self, log, version):
        self.log, self.version = log, version

    def execute(self, sql, params=None):
        self.log.append(sql.split()[0] + (" FOR UPDATE" if "FOR UPDATE" in sql else ""))
        version = self.version

        class Result:
            def fetchone(self):
                return (version,)

            def __iter__(self):
                return iter(())
        return Result()

    @contextmanager
    def cursor(self):
        log = self.log

        class Cursor:
            def executemany(self, sql, rows):
                log.append(sql.split()[0])
        yield Cursor()


class _FakeDb:
    driver_error = OSError

    def __init__(self):
        self.log, self.version = [], 1

    def describe(self):
        return "fake"

    def table(self, name):
        return name

    def jsonb(self, value):
        return value

    @contextmanager
    def connection(self):
        yield _FakeConn(self.log, self.version)


def test_a_warm_token_check_is_one_statement():
    from nuvel_mcp.db.stores import PostgresOAuthStore

    db = _FakeDb()
    store = PostgresOAuthStore(db, recheck_s=0)
    with store.reading():
        pass  # cold: loads the tables
    db.log.clear()
    with store.reading():
        pass
    assert db.log == ["SELECT"]  # the counter; no SET TRANSACTION
    db.version = 2  # another process wrote: reload, consistently
    db.log.clear()
    with store.reading():
        pass
    assert db.log[:3] == ["SELECT", "SET", "SELECT"]


def test_token_checks_within_the_recheck_window_skip_the_database(monkeypatch):
    from nuvel_mcp.db import stores

    clock = [100.0]
    monkeypatch.setattr(stores.time, "monotonic", lambda: clock[0])
    db = _FakeDb()
    store = stores.PostgresOAuthStore(db, recheck_s=0.5)
    with store.reading():
        pass  # cold load
    db.log.clear()
    for _ in range(50):
        clock[0] += 0.009
        with store.reading():
            pass
    assert db.log == []  # 0.45 s of token checks: no round trip
    db.version = 2  # another replica revoked a token
    clock[0] += 0.06  # the window has passed: seen on the next check
    with store.reading():
        pass
    assert db.log[:3] == ["SELECT", "SET", "SELECT"]
    db.log.clear()
    with store.transaction() as data:
        data["clients"] = {"c": {"client_id": "c"}}
    db.log.clear()
    with store.reading() as data:
        assert data["clients"] == {"c": {"client_id": "c"}}  # own write: at once
    assert db.log == []


@pytest.mark.parametrize("raw, expected", [("", 0.5), ("0", 0.0), ("1500", 1.5)])
def test_recheck_window_comes_from_the_environment(monkeypatch, raw, expected):
    from nuvel_mcp import cli

    monkeypatch.setenv("NUVEL_MCP_OAUTH_RECHECK_MS", raw)
    assert cli._oauth_recheck_s() == expected


@pytest.mark.parametrize("raw", ["-1", "5001", "half"])
def test_recheck_window_out_of_range_stops_the_server(monkeypatch, raw):
    from nuvel_mcp import cli

    monkeypatch.setenv("NUVEL_MCP_OAUTH_RECHECK_MS", raw)
    with pytest.raises(SystemExit):
        cli._oauth_recheck_s()


def _raw_connections(server, n, first_bytes):
    import socket
    socks = []
    for _ in range(n):
        sock = socket.create_connection(server.server_address[:2], timeout=TIMEOUT)
        if first_bytes:
            sock.sendall(first_bytes)
        socks.append(sock)
    return socks


def _wait_until(predicate):
    deadline = time.monotonic() + TIMEOUT
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def capped(tmp_path, monkeypatch):
    """A server behind a trusted proxy (no per-IP cap before headers) with
    room for four connections."""
    isolate_env(monkeypatch, tmp_path)
    server, thread = start(make_hub(tmp_path / "hub"), no_auth=True,
                           max_connections=4, trust_forwarded_for=True,
                           header_deadline=30.0, request_deadline=30.0)
    server.slots.min_idle = 0.2
    yield server
    server.stop()
    thread.join(TIMEOUT)


def _ping(server):
    conn = http.client.HTTPConnection(*server.server_address[:2], timeout=TIMEOUT)
    try:
        message = modern("tools/list")
        conn.request("POST", "/mcp", json.dumps(message),
                     {**headers_for(message), "X-Forwarded-For": "203.0.113.9"})
        return conn.getresponse().status
    except ConnectionError:
        return "refused"
    finally:
        conn.close()


def test_idle_connections_give_way_to_a_new_caller(capped):
    idle = _raw_connections(capped, 4, b"POST /mcp HT")  # slowloris
    try:
        assert _wait_until(lambda: capped.slots.free == 0)
        time.sleep(0.3)  # past min_idle
        assert [_ping(capped) for _ in range(3)] == [200, 200, 200]
        closed = 0
        for sock in idle:
            sock.settimeout(0.5)
            try:
                closed += sock.recv(1) == b""
            except (TimeoutError, OSError):
                pass
        assert closed >= 1  # an idle one was shut down to make room
    finally:
        for sock in idle:
            sock.close()


def test_busy_connections_are_never_evicted(capped):
    # Headers in, body not: each of these is a request being served.
    head = (b"POST /mcp HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            b"Content-Length: 100\r\n\r\n")
    busy = _raw_connections(capped, 4, head)
    try:
        assert _wait_until(lambda: capped.slots.free == 0)
        time.sleep(0.3)
        assert _ping(capped) in (503, "refused")
    finally:
        for sock in busy:
            sock.close()
    assert _wait_until(lambda: capped.slots.free == 4)
    assert _ping(capped) == 200


def test_a_just_opened_connection_is_not_evicted(capped):
    capped.slots.min_idle = 60.0
    idle = _raw_connections(capped, 4, b"")
    try:
        assert _wait_until(lambda: capped.slots.free == 0)
        assert _ping(capped) in (503, "refused")
    finally:
        for sock in idle:
            sock.close()
