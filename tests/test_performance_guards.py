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


class _FakeDb:
    driver_error = OSError

    def __init__(self):
        self.log, self.version = [], 1

    def describe(self):
        return "fake"

    def table(self, name):
        return name

    @contextmanager
    def connection(self):
        yield _FakeConn(self.log, self.version)


def test_a_warm_token_check_is_one_statement():
    from nuvel_mcp.db.stores import PostgresOAuthStore

    db = _FakeDb()
    store = PostgresOAuthStore(db)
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
