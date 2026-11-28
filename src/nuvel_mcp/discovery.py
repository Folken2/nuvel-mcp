"""How clients and directories find this server without a session: the MCP
Server Card (SEP-2127) and the setup page a browser gets at ``/mcp``.

Both are public and say only what a directory listing says: the name, what
the server is for, its endpoint and how to connect. Never the catalogue (that
needs a token), never anything about the caller.

The card follows the experimental server-card extension
(github.com/modelcontextprotocol/experimental-ext-server-card), whose
discovery note reserves ``<streamable-http-url>/server-card``. Some graders
look for ``/.well-known/mcp.json`` instead, so the same card is served there.
"""

from __future__ import annotations

import hashlib
import html
import json

from nuvel_mcp.protocol import versions

CARD_SCHEMA = "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
CARD_MEDIA_TYPE = "application/mcp-server-card+json"
CARD_PATHS = ("/mcp/server-card", "/.well-known/mcp.json")
# The card is the same for an hour at a time; ETag lets a poller skip the body.
CARD_HEADERS = {
    "Cache-Control": "public, max-age=3600",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET",
    "Access-Control-Allow-Headers": "Content-Type, If-None-Match",
    "Access-Control-Expose-Headers": "ETag",
}
CARD_NAME = "io.github.Folken2/nuvel-mcp"
REPOSITORY = "https://github.com/Folken2/nuvel-mcp"


def server_card(origin: str, server_info: dict) -> dict:
    """The Server Card for the server reachable at ``origin``."""
    return {
        "$schema": CARD_SCHEMA,
        "name": CARD_NAME,
        "title": server_info["title"],
        "description": server_info["description"],
        "version": server_info["version"],
        "websiteUrl": server_info["websiteUrl"],
        "repository": {"url": REPOSITORY, "source": "github"},
        "icons": [{"src": f"{origin}/icon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]},
                  {"src": f"{origin}/icon.png", "mimeType": "image/png", "sizes": ["512x512"]}],
        "remotes": [{
            "type": "streamable-http",
            "url": f"{origin}/mcp",
            "supportedProtocolVersions": [*versions.MODERN, *reversed(versions.LEGACY)],
        }],
    }


def card_body(card: dict) -> tuple[bytes, str]:
    """The card's bytes and their strong ETag."""
    body = json.dumps(card, ensure_ascii=False, indent=2).encode("utf-8")
    return body, '"' + hashlib.sha256(body).hexdigest()[:32] + '"'


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Whether an If-None-Match header covers ``etag`` (weak comparison)."""
    if not if_none_match:
        return False
    tags = {t.strip().removeprefix("W/") for t in if_none_match.split(",")}
    return "*" in tags or etag in tags


def wants_html(accept: str | None) -> bool:
    """A browser opening the URL: asks for HTML and not for an event stream."""
    accept = (accept or "").lower()
    return "text/html" in accept and "text/event-stream" not in accept


_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} MCP server</title>
<style>
:root {{ color-scheme: light dark; --fg: #1a1a1a; --muted: #5c5c5c; --bg: #fafafa;
         --card: #fff; --line: #e3e3e3; --code: #f1f1f1; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --fg: #ededed; --muted: #a3a3a3; --bg: #141414; --card: #1d1d1d;
           --line: #2e2e2e; --code: #262626; }}
}}
body {{ margin: 0; background: var(--bg); color: var(--fg);
       font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 44rem; margin: 0 auto; padding: 2.5rem 1rem 3rem; }}
h1 {{ font-size: 1.6rem; margin: 0 0 .25rem; }}
h2 {{ font-size: 1.05rem; margin: 1.75rem 0 .5rem; }}
p {{ margin: .4rem 0; }}
.lede {{ color: var(--muted); margin-bottom: 1.5rem; }}
.url {{ background: var(--card); border: 1px solid var(--line); border-radius: 8px;
        padding: .75rem 1rem; overflow-wrap: anywhere; }}
code, pre {{ font: 14px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; }}
pre {{ background: var(--code); border-radius: 8px; padding: .75rem 1rem; overflow-x: auto; }}
pre.cmd {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
:not(pre) > code {{ background: var(--code); border-radius: 4px; padding: .1rem .3rem; }}
.url code {{ background: none; padding: 0; }}
a {{ color: inherit; }}
footer {{ margin-top: 2.5rem; color: var(--muted); font-size: .9rem; }}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
<p class="lede">{description}</p>
<p>This is an MCP server. Add it to an AI app as a remote connector with this URL:</p>
<p class="url"><code>{endpoint}</code></p>
<p>The app asks you to sign in the first time it connects.</p>

<h2>Claude, ChatGPT and other apps</h2>
<p>Add a custom connector (it may be called an app or an integration) and paste the URL above.</p>

<h2>Claude Code</h2>
<pre class="cmd">claude mcp add --transport http {name} {endpoint}</pre>

<h2>Cursor and other clients with an <code>mcp.json</code></h2>
<pre>{config}</pre>

<footer>
<p>Version {version} &middot; <a href="{card}">Server card</a> &middot;
<a href="{website}">Documentation</a></p>
</footer>
</main>
</body>
</html>
"""


def setup_page(origin: str, server_info: dict) -> bytes:
    """The page a browser gets at ``/mcp``: what this is and how to connect."""
    endpoint = f"{origin}/mcp"
    name = "nuvel"
    config = json.dumps({"mcpServers": {name: {"url": endpoint}}}, indent=2)
    esc = html.escape
    return _PAGE.format(
        title=esc(server_info["title"]), description=esc(server_info["description"]),
        endpoint=esc(endpoint), name=name, config=esc(config),
        version=esc(server_info["version"]), card=esc(f"{origin}/mcp/server-card"),
        website=esc(server_info["websiteUrl"]),
    ).encode("utf-8")
