# nuvel-mcp

A dependency-free [MCP](https://modelcontextprotocol.io) server that exposes a
Nuvel skills hub (a directory of `SKILL.md` skills) to any MCP client, over
stdio or HTTP. It also records skill feedback, content-free run traces,
content-free page visits (UI events) and shared recipes. The server needs nothing beyond the Python standard library
(3.11+); Postgres storage is an optional extra.

## Install

`nuvel-mcp` is not on PyPI yet; install it from this repository:

```bash
pip install "git+https://github.com/Folken2/nuvel-mcp"

# or from a clone
git clone https://github.com/Folken2/nuvel-mcp && cd nuvel-mcp
pip install .

# or run it once without installing
uvx --from "git+https://github.com/Folken2/nuvel-mcp" nuvel-mcp serve --help
```

Optional extras (`pip install ".[postgres]"` from a clone):

| Extra | Installs | For |
|---|---|---|
| `postgres` | `psycopg[binary,pool]` | `NUVEL_MCP_DATABASE_URL` (Postgres storage) |
| `org-memory` | `nuvel-cli` | `serve --with-org-memory` |
| `test` | `pytest` | running the test suite |
| `conformance` | `mcp` (the official SDK) | `tests/test_conformance_sdk.py`, which drives this server with the SDK's client; test-only |

## Run

The package installs one console script, `nuvel-mcp` (`python -m nuvel_mcp`
is the same). An MCP client normally starts the server over stdio:

```bash
nuvel-mcp serve --skills-dir /path/to/skills-hub
```

The hub is a directory with an `index.json` and `<theme>/<name>/SKILL.md`
files, or a repository root with them under `skills/`. Without
`--skills-dir` the server starts in feedback-only mode. A client configuration
looks like:

```json
{"mcpServers": {"nuvel": {"command": "nuvel-mcp",
                          "args": ["serve", "--skills-dir", "/path/to/skills-hub"]}}}
```

Run `nuvel-mcp serve --help` for all flags (`--theme`, `--require`,
`--with-org-memory`, `--feedback-dir`, `--tools`, `--trace-store`,
`--recipe-store`, `--transport`, `--host`, `--port`, `--allow-remote`,
`--no-auth`, `--require-auth`). The other subcommands are `client`, `token`,
`db`, `clients` and `report`; `nuvel-mcp --help` lists them.

### Protocol versions

The server speaks MCP **2026-07-28** and, for older clients, 2024-11-05 to
2025-11-25, on the same stdio process and the same `/mcp` endpoint:

- A request that carries the 2026-07-28 envelope in `params._meta`
  (`io.modelcontextprotocol/protocolVersion` and
  `io.modelcontextprotocol/clientCapabilities`) is served statelessly: no
  `initialize`, no session. `server/discover` returns the supported versions
  and capabilities. Results carry `resultType`, the server's identity in
  `_meta`, and on discover, list and read results `ttlMs` and `cacheScope`
  (`private` whenever auth is on). An unsupported version gets `-32022` with
  the supported list.
- An `initialize` handshake opens a legacy session, answered with the
  client's version when it is one of those, else `2025-11-25`.

Over HTTP, a 2026-07-28 request must send `MCP-Protocol-Version`,
`Mcp-Method` and, for `tools/call`, `prompts/get` and `resources/read`,
`Mcp-Name` (plain, or `=?base64?...?=`), each matching the body; a mismatch
gets `400` with `-32020`. An unknown method is `404`. Requests are not batched.

Tools may ask the client for input mid-call (multi round-trip requests,
`resultType: "input_required"`). The `requestState` the client echoes back is
sealed with HMAC-SHA256 and bound to the caller, the call and a 10-minute
expiry. `nuvel-mcp serve` refuses to start an HTTP deployment (one with
`NUVEL_MCP_PUBLIC_URL`) without `NUVEL_MCP_STATE_KEY`: set the same key on
every replica, or a retry that reaches another process (or this one after a
restart) is refused. Locally (stdio, or HTTP without a public URL) each
process uses its own random key.

On a 2025-era session (one opened with `initialize`), which has no retry, the
server asks the client itself: it sends the `elicitation/create` (or
`sampling/createMessage`, `roots/list`) requests, waits for the replies, and
runs the tool again with every answer so far and its saved state. Over stdio
the requests share stdout; over Streamable HTTP the call is answered as an SSE
stream that carries the requests (send it alone, accepting
`text/event-stream`), and the replies come back as POSTs on the session; a
client that doesn't answer within 10 minutes ends the call. Elicitation needs
a session at 2025-06-18 or later that declared `elicitation`; otherwise, and on
the deprecated HTTP+SSE transport, the call gets an error saying why.

### Skills extension

The hub is served through the MCP Skills extension
(`io.modelcontextprotocol/skills`, declared in `server/discover` and
`initialize` with `directoryRead: true`). Every file of a skill is a resource
at `skill://<theme>/<name>/<file-path>` (the `SKILL.md` at
`skill://<theme>/<name>/SKILL.md`), and:

- `skills/list` (paginated) and `skills/get` (`uri` of a `SKILL.md`) return each
  skill's entry: its frontmatter as JSON and a manifest of every file with its
  `sha256:` digest and size.
- `resources/directory/read` lists a directory: a skill's root or a
  subdirectory, or `skill://<theme>` for the theme's skills.
- `resources/read` serves any file of a skill, as text when it is UTF-8, else
  base64. Files whose names start with `.`, `__pycache__` and symbolic links
  are never served. `skill://<theme>/<name>` still reads the `SKILL.md`.

The server reuses what it read from the hub for up to a second, so a change to
the hub's files shows in listings and reads within that second.

A skill is listed only when its frontmatter is in the strict YAML subset that
every common parser reads the same way (so a host comparing it with the file
sees no difference), its `name` matches the index entry and the Agent Skills
naming rules, it has a `description`, and it has at most 512 files and 16 MiB.
The server log names any skill left out and why when it starts.

### Tools

Six tools, each with one job, all on by default over HTTP and stdio:

| Tool | What it does |
|---|---|
| `find_skills` | With `query`, skills that match every word, best first; without, the themes and the catalogue page by page (`offset`, `next_offset`). |
| `read_skill` | A skill's `SKILL.md`, or one `## ` section. |
| `browse_skills` | Opens the skill browser (below) for the user to look through. |
| `record` | One content-free document, told apart by its `schema`: a run trace (`nuvel.skill_run/1`), a page visit (`nuvel.ui_event/1`, `/2`), a recipe signal (`nuvel.recipe_signal/2`) or a recipe (`nuvel.recipe/3`, its free text masked first). |
| `skill_health` | A skill's runs in the last 30 days (with `plugin`) and the suggestions you sent about it; locally, its feedback. |
| `suggest_fix` | What went wrong with a skill and how to fix it: how we hear what to improve. Over HTTP it is kept for the operator (below); on stdio it goes to the local feedback store and, with `suggested_fix`, is proposed (GitHub issue, relay or local queue). |

`record` doesn't carry the documents' JSON Schemas in its definition, so
conversations that never record pay nothing for them. Each is a resource,
`schema://nuvel/<name>/<version>` (e.g. `schema://nuvel/skill_run/1`), and a
rejected document comes back with its schema and the failing field paths,
since most hosts don't let the model read resources.

Releases up to 0.6 had fifteen tools. Their names still work for one release,
unlisted, each as the tool that replaced it (a `--tools` list too, with a
warning): `search_skills`, `list_skills` and `list_themes` (`find_skills`),
`get_skill` (`read_skill`), `check_skill_health` (`skill_health`),
`record_run_trace`, `record_ui_event`, `record_recipe_signal` and
`share_recipe` (`record`), `record_feedback` and `propose_improvement`
(`suggest_fix`, on stdio only: their old handlers write to the local feedback
store). `install_skill`, `audit_hub` and `fence_value` are gone: hosts load
skills from the server, and the server logs skills it leaves out. The server
logs the first call to each old name.

### Suggestions

`suggest_fix` is how callers tell us a skill went wrong. Over HTTP a suggestion
is the one caller free text the server keeps besides task results, so:

- **Screened.** A field holding an email address, a URL, a phone number or a
  number of six or more digits is refused, and the error names the field, never
  its text. Fields are capped (2,000 characters for what went wrong and the fix).
- **Operator only.** A caller can't read suggestions back; `skill_health`
  gives it a count of its own, by severity. You read them with `nuvel-mcp
  suggestions list [--skill NAME] [--days N] [--json]` (with the database
  settings, or `--feedback-dir` for the files).
- **Kept 90 days**, then deleted. Never logged, never relayed, never filed
  anywhere automatically. The tenant is the OAuth `client_id`. Files live under
  `<feedback-dir>/_suggestions/` (owner-only) or in the `suggestions` table.

### Tool definitions and results

Every tool in `tools/list` has a `title`, the four behaviour annotations
(`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) and an
`outputSchema` (`src/nuvel_mcp/tool_meta.py`). `find_skills`, `read_skill`,
`browse_skills` and `skill_health` are read-only; `record` and `suggest_fix`
only append (repeating a document's id changes nothing), and none is
destructive. Every result
carries `structuredContent` that matches the tool's output schema, and the same
JSON as text for clients that read only `content`.

`read_skill` returns at most 60,000 characters of a `SKILL.md` (about 15,000
tokens; hosts limit what one tool result may show the model). A longer one is
cut at a line, with `truncated: true`, `total_chars` and `sections`, the `## `
headings to read the rest by with `section`.

### MCP Apps: the skill browser

The server declares MCP Apps (`io.modelcontextprotocol/ui`). The
`browse_skills` tool (on by default over HTTP, read scope) opens the skill
browser, an interactive view at `ui://nuvel-skills/skill-browser`
(`text/html;profile=mcp-app`, linked through the tool's
`_meta.ui.resourceUri`): the user searches the hub, reads a skill and can send
"Use the <name> skill." to the chat. The view calls `browse_skills` and
`read_skill` through the host and needs no network, so it declares no CSP and
gets the hosts' restrictive default. A host without MCP Apps gets the same
data as the tool's result: up to 50 matches (or the catalog without a query),
as text and `structuredContent`. Views are not listed by `resources/list`.

When `record` is offered (the default) the browser records one
content-free visit as `nuvel.ui_event/2`, sent when the host closes the view:
plugin `nuvel-mcp` at the server's version, surface `skill-browser`, and how
often each of `search`, `open_skill`, `use_skill` and `back` happened, never a
query or a skill. `skill_health` with `plugin: "nuvel-mcp"` and
`skill_name: "skill-browser"` reports them. Leave `record` out of `--tools`
and the browser records nothing. `record` accepts `nuvel.ui_event/1` events
unchanged.

### Tasks

The server declares Tasks (`io.modelcontextprotocol/tasks`) to 2026-07-28
clients whenever it offers a tool that runs as a task. No shipped tool does
today, so it isn't declared; the machinery is in place for long-running tools
and agents. A `tools/call` of such a tool from a client that declares the
extension on that request is answered with `resultType: "task"` and a task id;
the client polls `tasks/get` (or listens with `subscriptions/listen` and
`taskIds`) until it is `completed`, `failed` or `cancelled`, and may
`tasks/cancel` it. Any other client gets the result directly. Over HTTP the
task methods need `Mcp-Name` set to the task id. A task whose tool asks for
input waits as `input_required` with its `inputRequests` (of kinds the client
declared); `tasks/update` delivers answers for the outstanding keys, and once
all are in the tool runs again with every answer so far. The answers are kept
in the task record under the same rules as its result. A task still waiting
when its server restarts can't resume: the next `tasks/update` fails it.

A task's result is the tool's output, so it is kept only for the task's TTL
(`NUVEL_MCP_TASK_TTL`, 24 hours by default), returned only to the caller that
started it (anyone else gets "Task not found"), never logged and never relayed.
Records live under `<feedback-dir>/_tasks/` (owner-only files) or, with a
database, in the `tasks` table. Tasks run on `NUVEL_MCP_TASK_WORKERS` workers
(default 4) in the server process; one still running when its server stops
reads as failed afterwards.

### Change notifications

`subscriptions/listen` (2026-07-28 requests only) opens a stream of change
notifications. The server honors `resourcesListChanged` (a skill added to or
removed from the hub) and `resourceSubscriptions` for skill files
(`skill://<theme>/<name>/<file>`, or a skill's earlier URI for its
`SKILL.md`), up to 256 URIs; the acknowledgment lists what it honors, and it
never promises `toolsListChanged` or `promptsListChanged`, since tools and
prompts don't change while it runs. Changes are found by polling the hub's
files every `NUVEL_MCP_WATCH_INTERVAL` seconds (default 2), from the moment
the stream opens; each replica watches its own copy.

Over HTTP the stream is the listen request's SSE response: it counts against
`NUVEL_MCP_MAX_STREAMS_PER_PRINCIPAL`, gets a keep-alive comment every ping
interval, ends when the token expires, and is cancelled by closing it; on
shutdown the server sends the listen request's result before closing. On stdio
the notifications share stdout, and `notifications/cancelled` with the listen
request's id ends one.

### Over HTTP

The HTTP transport (Streamable HTTP on `/mcp`, legacy SSE, OAuth 2.1) is part of
the same dependency-free package. It binds `127.0.0.1:8080` and requires an
OAuth token unless you pass `--no-auth` on a loopback bind. It also needs a
login provider: GitHub (`NUVEL_OAUTH_GITHUB_CLIENT_ID` and
`NUVEL_OAUTH_GITHUB_CLIENT_SECRET`) for interactive sign-in, or
`NUVEL_OAUTH_LOGIN=none` to accept only operator-issued clients. Create a
client for a trace-recording workload and serve:

```bash
nuvel-mcp client create --name acme-radar
NUVEL_OAUTH_LOGIN=none nuvel-mcp serve --transport http --skills-dir /path/to/skills-hub
```

`client create` prints a `client_id` and a `client_secret` (shown once). A
workload exchanges them for an access token with the `client_credentials` grant,
then sends it as a bearer token to `/mcp`. On the default loopback bind the
server is `http://127.0.0.1:8080`; for a remote deployment use its public URL,
`$NUVEL_MCP_PUBLIC_URL`, instead:

```bash
curl -s -u "$NUVEL_CLIENT_ID:$NUVEL_CLIENT_SECRET" \
  -d grant_type=client_credentials "http://127.0.0.1:8080/token"
# -> {"access_token": "...", ...}; call /mcp with
#    Authorization: Bearer $ACCESS_TOKEN
```

Clients can also sign in without registering, with a Client ID Metadata
Document (MCP 2026-07-28): a `client_id` that is an https URL serving the
client's name and redirect URIs. The server fetches it (https only, public
addresses only, no redirects, at most 5 KB), keeps it as long as its
`Cache-Control` allows, and accepts only redirect URIs on loopback, on the
document's own host or in `NUVEL_OAUTH_REDIRECT_ALLOWLIST`; the consent page
names the document's host. `NUVEL_OAUTH_CIMD=0` turns this off and
`NUVEL_OAUTH_CIMD_HOSTS` limits it to listed hosts. Dynamic registration
(`/register`, deprecated in 2026-07-28) still works and echoes
`application_type`. Over authenticated HTTP, `server/discover` declares the
OAuth client credentials extension.

For an MCP client that can only be given a URL (a Claude custom connector with
no sign-in), `nuvel-mcp client create --name alice --url-key` prints a
per-client `connector_url` (`$NUVEL_MCP_PUBLIC_URL/mcp/k/<key>`) once; add
`--expires-in DAYS` for a key that stops working after that long. To rotate a
key, issue a new one, hand it out, then `client delete` the old client.

With `NUVEL_OAUTH_LOGIN=none` the server publishes no OAuth discovery
(`/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server`
answer 404, and a 401 names no `resource_metadata`), so a host adding a key URL
never starts a sign-in it can't finish. Operator-issued clients call `/token`
directly, as above.

Over HTTP every tool is on by default; `--tools` narrows the set. The tenant
of each recorded document and suggestion is the OAuth `client_id`.

Two things answer without a token, so people and directories can find the
server. The Server Card (the MCP server-card extension's format: name,
description, version, website, icons and the `/mcp` endpoint with its protocol
versions) is at `/mcp/server-card` and, for graders that look there, at
`/.well-known/mcp.json`, readable from any origin, cached for an hour, with an
`ETag`. A browser opening `/mcp` gets a page with the endpoint and how to add
it to Claude, ChatGPT, Claude Code and Cursor. Neither shows the catalogue. Set
`NUVEL_MCP_WEBSITE_URL` to your own site so directories match the server to
your listing.

The `Dockerfile` in this repository builds an HTTP server image for container
platforms. The [deployment guide](https://folken2.github.io/nuvel/how-to/deploy-skills-mcp/)
covers TLS, scopes, the interactive flow and what is exposed over HTTP.

### Storage and usage insights

State lives in files by default. Set `NUVEL_MCP_DATABASE_URL` (for example a
Neon pooled connection string) and OAuth, run traces, UI events, recipes and a per-request
usage log all go to Postgres instead; that needs the `postgres` extra, and the
package itself stays dependency-free. The schema is migrated at startup;
`nuvel-mcp db migrate|status|import` manage it, and `db import` copies existing
files in. See
[Store everything in Postgres](https://folken2.github.io/nuvel/how-to/deploy-skills-mcp/#store-everything-in-postgres-neon).

With a database, each request is logged for the operator: when, which OAuth
client, method and tool name (known names only), outcome, error code, latency,
the session's client app (`initialize` `clientInfo` name and version, sanitized
to 64 safe characters) and, optionally, the caller's country. IP addresses,
tool arguments and any other content are never stored. The country needs
`NUVEL_MCP_GEOIP_CSV` pointing at the DB-IP "IP to Country Lite" CSV, which you
download yourself (CC BY 4.0: credit "IP Geolocation by DB-IP"); turn it off
with `NUVEL_MCP_RECORD_COUNTRY=0`. `nuvel-mcp clients label|list` records who is
behind a client id, and `nuvel-mcp report [--days 7] [--json]` prints the usage
report. Nothing is pruned automatically: delete old `usage_events` rows with SQL.
See [Usage insights](https://folken2.github.io/nuvel/how-to/deploy-skills-mcp/#usage-insights-what-is-collected)
for exactly what is collected and retention.

## Environment variables

All are optional. Command-line flags, where they exist, take precedence.

| Variable | Default | Meaning |
|---|---|---|
| `NUVEL_FEEDBACK_DIR` | `~/.nuvel/feedback` | Local feedback store (feedback, queued proposals, run traces, UI events, recipes); `--feedback-dir` overrides it. |
| `NUVEL_FEEDBACK_URL` | unset | Relay URL that run traces, UI events, recipe signals and recipes are also sent to, and that `suggest_fix` uses when it cannot file a GitHub issue. |
| `GITHUB_TOKEN` | unset | Lets `suggest_fix` file a GitHub issue. |
| `NUVEL_MCP_APP_NAME`, `NUVEL_MCP_USER_ID` | `nuvel-skills`, `default` | App name and user id for `--with-org-memory`. |
| `NUVEL_MCP_DATABASE_URL` | unset | Postgres connection string; moves every store to Postgres. |
| `NUVEL_MCP_DATABASE_SCHEMA` | `nuvel_mcp` | Postgres schema. |
| `NUVEL_MCP_DATABASE_POOL_MAX` | `10` | Connection pool size. |
| `NUVEL_MCP_DATABASE_AUTO_MIGRATE` | `1` | Migrate the schema at startup. |
| `NUVEL_MCP_USAGE` | `1` | Write the per-request usage log (database only). |
| `NUVEL_MCP_GEOIP_CSV` | unset | DB-IP country CSV for the usage log's country. |
| `NUVEL_MCP_RECORD_COUNTRY` | `1` | `0` stops recording the country. |
| `NUVEL_MCP_OAUTH_STORE` | `~/.nuvel/oauth.json` | OAuth store file (without a database). |
| `NUVEL_MCP_OAUTH_RECHECK_MS` | `500` | With a database: milliseconds a token check trusts the last read of the OAuth store's change counter (0 to 5000; 0 reads it on every check). A client created or revoked by another process or replica is seen within this time; this process's own changes at once. |
| `NUVEL_MCP_WEBSITE_URL` | the project's GitHub page | `websiteUrl` in the server's metadata and Server Card (an `https://` URL). |
| `NUVEL_MCP_PUBLIC_URL` | unset | Public base URL of a remote HTTP server (OAuth resource and issuer). |
| `NUVEL_MCP_ACCESS_TOKEN` | unset | Bearer token the stdio server checks with `--require-auth`. |
| `NUVEL_MCP_TASK_TTL` | `86400` | Seconds a task and its result are kept (60 to 604800). |
| `NUVEL_MCP_TASK_WORKERS` | `4` | Tasks run at once in one server process (1 to 64); the rest wait. |
| `NUVEL_MCP_WATCH_INTERVAL` | `2` | Seconds between checks of the hub's files for `subscriptions/listen` streams (0.05 to 3600). |
| `NUVEL_MCP_STATE_KEY` | random per process | Key(s) sealing the `requestState` of multi round-trip requests: 32 or more random bytes, base64; comma-separate several to rotate (the first signs, any opens). Set the same value on every replica. Required with `NUVEL_MCP_PUBLIC_URL`; an invalid key stops the server. |
| `NUVEL_OAUTH_LOGIN` | GitHub login | `none` disables interactive login (operator-issued clients only). |
| `NUVEL_OAUTH_GITHUB_CLIENT_ID`, `NUVEL_OAUTH_GITHUB_CLIENT_SECRET` | unset | GitHub OAuth app for the interactive login. |
| `NUVEL_OAUTH_ALLOWED_USERS` | unset | Comma-separated GitHub users allowed to sign in. |
| `NUVEL_OAUTH_REDIRECT_ALLOWLIST` | unset | Comma-separated extra redirect URIs accepted at registration (and in client metadata documents). |
| `NUVEL_OAUTH_CIMD` | `1` | `0` stops accepting clients named by a Client ID Metadata Document URL. |
| `NUVEL_OAUTH_CIMD_HOSTS` | unset | Comma-separated hosts whose metadata documents are accepted; unset accepts any public host. |
| `NUVEL_OAUTH_DEV_LOGIN` | unset | `1` enables a local development login page (not for production). |
| `NUVEL_MCP_ALLOWED_ORIGINS` | unset | Comma-separated extra `Origin` values the HTTP transport accepts. |
| `NUVEL_MCP_TRUST_FORWARDED_FOR` | unset | `1` takes the caller's IP from `X-Forwarded-For` (only behind a proxy that appends it). |
| `NUVEL_MCP_MAX_BODY_BYTES` | `1048576` | Request body cap. |
| `NUVEL_MCP_MAX_CONNECTIONS` | `128` | Concurrent connections. When full, the longest-idle connection (waiting 1 s or more for its next request) is closed to admit a new one; with none idle, excess gets `503`. |
| `NUVEL_MCP_MAX_CONNECTIONS_PER_IP` | `16` | Concurrent connections per client IP. |
| `NUVEL_MCP_MAX_SESSIONS` | `64` | Open MCP sessions. |
| `NUVEL_MCP_MAX_SESSIONS_PER_PRINCIPAL` | `8` | Open sessions per OAuth principal. |
| `NUVEL_MCP_MAX_STREAMS_PER_PRINCIPAL` | `4` | Open SSE streams per OAuth principal. |
| `NUVEL_MCP_SESSION_TTL` | `3600` | Idle session lifetime, seconds. |
| `NUVEL_MCP_READ_TIMEOUT` | `30` | Socket read and keep-alive idle timeout, seconds. |
| `NUVEL_MCP_REQUEST_DEADLINE` | `30` | Total time to receive one request, seconds. |
| `NUVEL_MCP_HEADER_DEADLINE` | `5` | Time to receive the request headers, seconds. |

Invalid HTTP limits stop the server at startup.

## Relationship to the `nuvel` CLI

[`nuvel-cli`](https://github.com/Folken2/nuvel) (the `nuvel` command) depends
on this package: `nuvel mcp serve` delegates to `nuvel-mcp serve`, and the old
`nuvel.mcp` import path is a deprecated shim, so import `nuvel_mcp` instead.
`nuvel-mcp` does not depend on the CLI; it is only needed for
`--with-org-memory` (the `org-memory` extra). The two are versioned and
released separately; see [CHANGELOG.md](CHANGELOG.md).

## Development

```bash
python -m venv .venv
.venv/bin/pip install -e ".[test]"
.venv/bin/python -m pytest tests/ -q
```

The Postgres tests run when `NUVEL_MCP_TEST_DATABASE_URL` points at a
throwaway database (and the `postgres` extra is installed); otherwise they are
skipped. `pip install -e ".[test,conformance]"` adds the official MCP SDK, and
`tests/test_conformance_sdk.py` then drives the server with its client in both
protocol eras, over stdio and HTTP. With Node and Playwright installed,
`tests/test_apps_view.py` also runs the skill browser in Chromium through a
minimal Apps host (`tests/apps_host.js`); set `NUVEL_MCP_SCREENSHOT_DIR` to keep
its screenshots (`NUVEL_MCP_REQUIRE_BROWSER=1` makes it fail rather than skip
when the browser is missing). CI (`.github/workflows/tests.yml`) runs the suite on
Python 3.11–3.13, the browser check, a clean-install smoke test and the Postgres
suites. The recorded clean-install
and CI results are in [docs/verification.md](docs/verification.md).

## Releasing

`nuvel-mcp` is not on PyPI yet, so a git tag is the release: `nuvel` pins
`nuvel-mcp @ git+https://github.com/Folken2/nuvel-mcp@vX.Y.Z`.

1. Set `version = "X.Y.Z"` in `pyproject.toml` (no `.devN` suffix).
2. In `CHANGELOG.md`, rename `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`, add a
   new empty `[Unreleased]` section above it and update the links at the end.
3. Merge to `main`, then tag the merged commit and push the tag:

   ```bash
   git tag -a vX.Y.Z -m "nuvel-mcp X.Y.Z"
   git push origin vX.Y.Z
   ```

The tag must point at a commit whose `pyproject.toml` declares `X.Y.Z`;
otherwise the installed distribution reports a different version.

## License

MIT; see [LICENSE](LICENSE).
