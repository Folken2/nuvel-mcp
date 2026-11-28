"""Asking a 2025-era (initialize) session for input mid-call.

A handler raises InputRequired once, for both eras; on a legacy session the
server sends the requests itself and runs the handler again with the replies.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import queue
import threading
import urllib.parse

import pytest

from _mcp_http_helpers import TIMEOUT, isolate_env, make_hub, start
from nuvel_mcp import http_transport
from nuvel_mcp.protocol import envelope, mrtr
from nuvel_mcp.server import SkillsMCPServer


def question(key, text, mode="form"):
    params = {"mode": mode, "message": text}
    if mode == "url":
        params.update(url="https://example.com/verify", elicitationId="x")
    else:
        params["requestedSchema"] = {"type": "object", "properties": {"v": {"type": "string"}}}
    return {key: {"method": "elicitation/create", "params": params}}


def asking_tool(rounds):
    def tool(args):
        context = envelope.current_request.get()
        answered = context.input_responses if context is not None else {}
        for number, questions in enumerate(rounds):
            if not set(questions) <= set(answered):
                raise mrtr.InputRequired({k: v for k, v in questions.items() if k not in answered},
                                         state={"round": number})
        return {"answers": {k: v["content"]["v"] for k, v in answered.items()},
                "state": context.state}
    return tool


def initialize(version="2025-11-25", caps=None):
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": version, "clientInfo": {"name": "t", "version": "0"},
        "capabilities": {"elicitation": {}} if caps is None else caps}}


def tools_call(msg_id=2):
    return {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
            "params": {"name": "ask", "arguments": {}}}


def reply(request, value=None, error=False):
    if error:
        return {"jsonrpc": "2.0", "id": request["id"], "error": {"code": -1, "message": "no"}}
    return {"jsonrpc": "2.0", "id": request["id"],
            "result": {"action": "accept", "content": {"v": value}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    return tmp_path


class Stdio:
    """The real serve() loop on pipes, in a thread."""

    def __init__(self, server):
        read_in, self._write_in = os.pipe()
        read_out, write_out = os.pipe()
        self._in = os.fdopen(self._write_in, "w", buffering=1)
        self._out = os.fdopen(read_out, "r")
        stdin, stdout = os.fdopen(read_in, "r"), os.fdopen(write_out, "w", buffering=1)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._serve, args=(server, stdin, stdout), daemon=True).start()
        threading.Thread(target=self._read, daemon=True).start()

    @staticmethod
    def _serve(server, stdin, stdout):
        server.serve(stdin, stdout)
        stdout.close()

    def _read(self):
        for line in self._out:
            self.lines.put(json.loads(line))

    def send(self, message):
        self._in.write(json.dumps(message) + "\n")

    def next(self):
        return self.lines.get(timeout=TIMEOUT)

    def close(self):
        self._in.close()


def stdio_with(env, tool, **init):
    server = SkillsMCPServer(None)
    server._tools["ask"] = tool
    io_ = Stdio(server)
    io_.send(initialize(**init))
    assert io_.next()["result"]["protocolVersion"] == init.get("version", "2025-11-25")
    return io_


def test_stdio_asks_the_client_and_answers_the_call(env):
    io_ = stdio_with(env, asking_tool([question("name", "Your name?")]))
    try:
        io_.send(tools_call())
        request = io_.next()
        assert request["method"] == "elicitation/create" and request["id"].startswith("nuvel-ask-")
        assert request["params"]["message"] == "Your name?"
        io_.send(reply(request, "Ada"))
        response = io_.next()
        assert response["id"] == 2 and response["result"]["isError"] is False
        assert json.loads(response["result"]["content"][0]["text"]) == {
            "answers": {"name": "Ada"}, "state": {"round": 0}}
    finally:
        io_.close()


def test_stdio_asks_again_for_a_second_round(env):
    io_ = stdio_with(env, asking_tool([question("a", "A?"), question("b", "B?")]))
    try:
        io_.send(tools_call())
        io_.send(reply(io_.next(), "1"))
        second = io_.next()
        assert second["params"]["message"] == "B?"
        io_.send(reply(second, "2"))
        assert json.loads(io_.next()["result"]["content"][0]["text"])["answers"] == {
            "a": "1", "b": "2"}
    finally:
        io_.close()


def test_stdio_a_refused_request_fails_the_call(env):
    io_ = stdio_with(env, asking_tool([question("name", "Your name?")]))
    try:
        io_.send(tools_call())
        io_.send(reply(io_.next(), error=True))
        error = io_.next()["error"]
        assert error == {"code": -32600, "message": "The client did not answer the server's request"}
    finally:
        io_.close()


def test_other_requests_are_served_while_one_waits(env):
    io_ = stdio_with(env, asking_tool([question("name", "Your name?")]))
    try:
        io_.send(tools_call(msg_id=2))
        request = io_.next()
        io_.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert io_.next()["id"] == 3
        io_.send(reply(request, "Ada"))
        assert io_.next()["id"] == 2
    finally:
        io_.close()


@pytest.mark.parametrize("init, needle", [
    ({"caps": {}}, "capability"),
    ({"version": "2025-03-26"}, "2025-06-18"),
], ids=["no elicitation declared", "before elicitation existed"])
def test_a_session_that_cannot_be_asked_gets_an_error(env, init, needle):
    io_ = stdio_with(env, asking_tool([question("name", "Your name?")]), **init)
    try:
        io_.send(tools_call())
        error = io_.next()["error"]
        assert error["code"] == -32600 and needle in error["message"]
    finally:
        io_.close()


def test_url_elicitation_needs_the_url_capability(env):
    io_ = stdio_with(env, asking_tool([question("k", "Verify", mode="url")]),
                     caps={"elicitation": {"form": {}}})
    try:
        io_.send(tools_call())
        assert "capability" in io_.next()["error"]["message"]
    finally:
        io_.close()


# --- Streamable HTTP ----------------------------------------------------------------------

@pytest.fixture
def httpd(env):
    server, thread = start(make_hub(env / "hub"), no_auth=True)
    server.mcp._tools["ask"] = asking_tool([question("name", "Your name?")])
    server.mcp._allowed_tools = server.mcp._allowed_tools | {"ask"}
    yield server
    server.stop()
    thread.join(TIMEOUT)


def post(httpd, body, headers):
    url = urllib.parse.urlsplit(httpd.url)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=TIMEOUT)
    conn.request("POST", "/mcp", body=json.dumps(body),
                 headers={"Content-Type": "application/json", **headers})
    return conn, conn.getresponse()


def session_of(httpd) -> str:
    conn, response = post(httpd, initialize(), {"Accept": "application/json, text/event-stream"})
    response.read()
    conn.close()
    return response.getheader("Mcp-Session-Id")


def events(response):
    data = []
    while True:
        line = response.fp.readline()
        if not line:
            return
        line = line.decode().rstrip("\n")
        if line.startswith("data: "):
            data.append(line[6:])
        elif line == "" and data:
            yield json.loads("".join(data))
            data = []


def test_http_asks_on_the_calls_own_stream(httpd):
    sid = session_of(httpd)
    accept = {"Accept": "application/json, text/event-stream", "Mcp-Session-Id": sid}
    conn, response = post(httpd, tools_call(), accept)
    try:
        assert response.status == 200 and response.getheader("Content-Type") == "text/event-stream"
        stream = events(response)
        request = next(stream)
        assert request["method"] == "elicitation/create"
        reply_conn, reply_response = post(httpd, reply(request, "Ada"), accept)
        assert reply_response.status == 202
        reply_conn.close()
        final = next(stream)
        assert final["id"] == 2
        assert json.loads(final["result"]["content"][0]["text"])["answers"] == {"name": "Ada"}
    finally:
        response.close()
        conn.close()


def test_http_without_an_event_stream_gets_an_error(httpd):
    sid = session_of(httpd)
    conn, response = post(httpd, tools_call(), {"Accept": "application/json",
                                                "Mcp-Session-Id": sid})
    body = json.loads(response.read())
    conn.close()
    assert body["error"]["code"] == -32600 and "text/event-stream" in body["error"]["message"]


def test_http_a_client_that_never_answers_times_out(httpd, monkeypatch):
    monkeypatch.setattr(http_transport, "ASK_TIMEOUT", 0.3)
    sid = session_of(httpd)
    conn, response = post(httpd, tools_call(), {"Accept": "text/event-stream",
                                                "Mcp-Session-Id": sid})
    try:
        stream = events(response)
        assert next(stream)["method"] == "elicitation/create"
        final = next(stream)
        assert final["error"]["message"] == "The client did not answer the server's request"
    finally:
        response.close()
        conn.close()


def test_the_deprecated_sse_transport_cannot_carry_it():
    from nuvel_mcp.protocol.legacy import Ask, LegacySession

    pending = Ask(7, "tools/call", {}, LegacySession("2025-11-25", {}), question("k", "?"))
    error = http_transport._cannot_ask(pending, "the deprecated HTTP+SSE transport")["error"]
    assert error["code"] == -32600 and "HTTP+SSE" in error["message"]
    assert http_transport._cannot_ask({"id": 1}, "x") == {"id": 1}
