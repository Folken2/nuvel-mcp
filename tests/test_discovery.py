"""Finding the server without a session: the Server Card and the setup page
a browser gets at /mcp. Both are public, on a server that requires sign-in."""

from __future__ import annotations

import http.client
import json

import jsonschema
import pytest

from _mcp_http_helpers import TIMEOUT, isolate_env, make_hub, make_provider, start
from nuvel_mcp import discovery
from nuvel_mcp.server import SERVER_INFO

# The card's shape from the server-card extension's schema.json ($defs/ServerCard),
# the parts this server uses.
CARD_SCHEMA = {
    "type": "object",
    "required": ["$schema", "description", "name", "version"],
    "properties": {
        "$schema": {"const": discovery.CARD_SCHEMA},
        "name": {"type": "string", "minLength": 3, "maxLength": 200,
                 "pattern": "^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$"},
        "version": {"type": "string", "maxLength": 255},
        "description": {"type": "string", "minLength": 1, "maxLength": 100},
        "title": {"type": "string", "minLength": 1, "maxLength": 100},
        "websiteUrl": {"type": "string", "pattern": "^https://"},
        "repository": {"type": "object", "required": ["source", "url"]},
        "icons": {"type": "array", "items": {"type": "object", "required": ["src"],
                                             "properties": {"src": {"type": "string"}}}},
        "remotes": {"type": "array", "items": {
            "type": "object", "required": ["type", "url"],
            "properties": {"type": {"enum": ["sse", "streamable-http"]},
                           "url": {"type": "string", "pattern": "^https?://[^\\s]+$"},
                           "supportedProtocolVersions": {"type": "array",
                                                         "items": {"type": "string"}}}}},
    },
}


@pytest.fixture
def httpd(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    server, thread = start(make_hub(tmp_path / "hub"), make_provider(tmp_path / "oauth.json"))
    yield server
    server.stop()
    thread.join(TIMEOUT)


def _get(server, path, headers=None, method="GET"):
    conn = http.client.HTTPConnection(*server.server_address[:2], timeout=TIMEOUT)
    try:
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


@pytest.mark.parametrize("path", discovery.CARD_PATHS)
def test_the_server_card_is_public_and_valid(httpd, path):
    status, headers, body = _get(httpd, path, {"Origin": "https://directory.example"})
    assert status == 200
    assert headers["Content-Type"] == "application/mcp-server-card+json"
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert headers["Cache-Control"] == "public, max-age=3600"
    card = json.loads(body)
    jsonschema.validate(card, CARD_SCHEMA)
    origin = httpd.url
    assert card["remotes"][0] == {"type": "streamable-http", "url": f"{origin}/mcp",
                                  "supportedProtocolVersions": card["remotes"][0][
                                      "supportedProtocolVersions"]}
    assert card["remotes"][0]["supportedProtocolVersions"][0] == "2026-07-28"
    assert card["version"] == SERVER_INFO["version"]
    assert card["websiteUrl"] == SERVER_INFO["websiteUrl"]
    # Nothing from the catalogue: that needs a token.
    assert b"rollback" not in body and b"onboarding" not in body


def test_both_card_paths_serve_the_same_card(httpd):
    assert _get(httpd, discovery.CARD_PATHS[0])[2] == _get(httpd, discovery.CARD_PATHS[1])[2]


def test_an_unchanged_card_is_not_sent_again(httpd):
    _, headers, _ = _get(httpd, "/mcp/server-card")
    status, again, body = _get(httpd, "/mcp/server-card", {"If-None-Match": headers["ETag"]})
    assert status == 304 and body == b"" and again["ETag"] == headers["ETag"]
    assert _get(httpd, "/mcp/server-card", {"If-None-Match": '"other"'})[0] == 200


def test_the_card_preflight_is_open(httpd):
    status, headers, _ = _get(httpd, "/mcp/server-card", {
        "Origin": "https://directory.example", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "If-None-Match"}, method="OPTIONS")
    assert status == 204
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert "If-None-Match" in headers["Access-Control-Allow-Headers"]


def test_a_browser_at_mcp_gets_the_setup_page_without_signing_in(httpd):
    status, headers, body = _get(httpd, "/mcp", {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
    assert status == 200
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    page = body.decode()
    assert f"{httpd.url}/mcp" in page
    assert "claude mcp add --transport http nuvel" in page
    assert b"rollback" not in body  # no catalogue


def test_a_client_at_mcp_still_needs_a_token(httpd):
    status, headers, _ = _get(httpd, "/mcp", {"Accept": "text/event-stream"})
    assert status == 401 and "resource_metadata" in headers["WWW-Authenticate"]
    # Asking for both is a client, not a browser.
    status, _, _ = _get(httpd, "/mcp", {"Accept": "text/html, text/event-stream"})
    assert status == 401


def test_the_setup_page_escapes_what_it_shows():
    info = {**SERVER_INFO, "title": "<b>x</b>"}
    page = discovery.setup_page('https://h.example"><script>', info).decode()
    assert "<script>" not in page and "<b>x</b>" not in page


def test_server_info_names_a_website_and_says_what_it_is():
    assert SERVER_INFO["websiteUrl"].startswith("https://")
    assert 1 <= len(SERVER_INFO["description"]) <= 100
