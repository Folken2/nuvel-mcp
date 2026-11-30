# Changelog

All notable changes to `nuvel-mcp` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

0.5.0 is the first release of `nuvel-mcp` as its own package. Until 0.4.0
the server shipped inside `nuvel-cli` as `nuvel.mcp`; that history is in the
[`nuvel` changelog](https://github.com/Folken2/nuvel/blob/main/CHANGELOG.md).
From here on the package is versioned and released on its own.

## [Unreleased]

### Fixed

- `serve --help` named retired tools in `--feedback-dir` and `--trace-store`
  (`record_feedback`, `check_skill_health`, `record_run_trace`, ...); it now
  names `suggest_fix`, `skill_health` and `record`.
- A task could end `failed` ("interrupted") right as it moved to
  `input_required`: `tasks/get` read it while it ran, the worker then stored its
  new status and stopped, and the stale copy looked orphaned. A task that looks
  lost is now read again before it is failed.

## [0.7.1] - 2026-11-30

### Fixed

- With `NUVEL_OAUTH_LOGIN=none`, a connector added with a URL key failed with a
  registration error: the server still published OAuth discovery, so the host
  started a sign-in, then found no `/register`. In that mode the two
  `/.well-known/oauth-*` documents now answer 404 and a 401 names no
  `resource_metadata`. `client_credentials` at `/token` is unchanged.

## [0.7.0] - 2026-11-29

MCP 2026-07-28 alongside the earlier versions, the Skills, Apps and Tasks
extensions, and six tools instead of fifteen. Before upgrading:

- **Tools are renamed.** The old names still answer for this release, unlisted
  (see *Deprecated*); hosts only show listed tools, so clients that look a
  tool up by its old name (the chief-of-staff plugin before 0.10.0) send
  nothing until they are updated.
- **`install_skill`, `fence_value` and `nuvel_mcp.installer` are gone**
  (see *Removed*).
- **`NUVEL_MCP_STATE_KEY` is required** with `NUVEL_MCP_PUBLIC_URL`.
- **Two new migrations** (0005 `tasks`, 0006 `suggestions`) run at start
  unless auto-migrate is off.

### Added

- MCP **2026-07-28**, alongside 2024-11-05 to 2025-11-25 on the same stdio
  process and `/mcp` endpoint. A request carrying the per-request `_meta`
  envelope is served statelessly: `server/discover`, `resultType` on every
  result, the server's identity in result `_meta`, and `ttlMs` / `cacheScope`
  on discover, list and read results. Unsupported versions get `-32022`, the
  removed methods (`ping`, `logging/setLevel`, resource subscriptions) `-32601`.
- Over HTTP, 2026-07-28 requests need no session; `MCP-Protocol-Version`,
  `Mcp-Method` and `Mcp-Name` are checked against the body (`400`, `-32020`),
  and the status follows the error code (`404` for an unknown method).
- Multi round-trip requests in the kernel (`nuvel_mcp.protocol.mrtr`): a tool
  can ask the client for input with `input_required`; `requestState` is sealed
  with HMAC-SHA256 and bound to the caller, the call and an expiry
  (`NUVEL_MCP_STATE_KEY`).
- Legacy (2025-era) sessions can be asked for input mid-call: the server sends
  `elicitation/create` (or sampling, roots) itself and resumes the call with
  the replies, over stdio and over Streamable HTTP (an SSE response; 10-minute
  limit), when the session declared the capability.
- The MCP Skills extension (`io.modelcontextprotocol/skills`, with
  `directoryRead`): `skills/list` (paginated), `skills/get` and
  `resources/directory/read`, and every file of a skill readable at
  `skill://<theme>/<name>/<file-path>`. Each entry carries the skill's
  frontmatter as JSON and a manifest of its files with `sha256:` digests and
  sizes. A skill whose frontmatter falls outside the strict YAML subset, whose
  name differs from the index or breaks the Agent Skills rules, that has no
  `description`, or that exceeds 512 files or 16 MiB is left out of the
  listing, and the log says why.
- `nuvel_mcp.frontmatter`: a strict SKILL.md frontmatter reader that refuses
  what YAML 1.1 and 1.2 parsers read differently. The `conformance` extra adds
  PyYAML to check it.
- `subscriptions/listen` for 2026-07-28 clients: `resourcesListChanged` and
  `resourceSubscriptions` for skill files (up to 256 URIs), found by polling
  the hub every `NUVEL_MCP_WATCH_INTERVAL` seconds (default 2). The
  acknowledgment names what is honored; tools and prompts are never promised.
  Over HTTP the stream is an SSE response under the per-principal stream cap,
  closed by the client to cancel, and ended by the server with the listen
  result on shutdown; on stdio, `notifications/cancelled` ends one.
  `server/discover` declares `resources: {"listChanged": true, "subscribe":
  true}` when a hub is served; `initialize` doesn't.
- MCP Apps (`io.modelcontextprotocol/ui`) and the first view, the skill
  browser (`ui://nuvel-skills/skill-browser`), opened by the `browse_skills`
  tool: search the hub, read a skill, and send "Use the <name> skill." to the
  chat. A self-contained HTML file in the package; no network, no CSP
  declared. Hosts without Apps get up to 50 matches (or the catalogue) as
  data. When `record` is offered, the browser records one content-free visit
  as `nuvel.ui_event/2` (plugin `nuvel-mcp`, surface `skill-browser`, event
  ids checked against the server's catalogue) when the host closes it.
- Tasks (`io.modelcontextprotocol/tasks`) for 2026-07-28 clients:
  `tasks/get`, `tasks/update` and `tasks/cancel`, `notifications/tasks` through
  `subscriptions/listen` (`taskIds`), and `Mcp-Name` routing by task id over
  HTTP. A task tool becomes a task only for clients that declare the
  extension, and can ask for input (`input_required`, answered through
  `tasks/update`). Results are kept for `NUVEL_MCP_TASK_TTL` (default 24
  hours), only for the tenant that started them, never logged or relayed;
  records are owner-only files under `<feedback-dir>/_tasks/` or the Postgres
  `tasks` table (migration 0005). Tasks run on `NUVEL_MCP_TASK_WORKERS`
  (default 4) in-process workers; one whose server stopped reads as failed.
  No shipped tool runs as a task yet, so the
  extension is declared only when one does.
- `record`: one tool for every content-free document (run traces, page visits
  in `nuvel.ui_event/1` or `/2`, recipe signals, recipes), told apart by its
  `schema` field. The document schemas are resources at
  `schema://nuvel/<name>/<version>`, and a rejected document comes back with
  its schema and the failing field paths.
- `suggest_fix` over HTTP: what went wrong with a skill and how to fix it.
  Suggestions are screened (emails, URLs, phone numbers and long numbers
  refused by field), kept 90 days for the operator (`nuvel-mcp suggestions
  list`; Postgres table `suggestions`, migration 0006), counted for their
  sender in `skill_health`, and never logged, relayed or filed automatically.
  On stdio it writes the local feedback store and proposes the fix, as
  `record_feedback` and `propose_improvement` did.
- Every tool has a `title`, behaviour annotations (`readOnlyHint`,
  `destructiveHint`, `idempotentHint`, `openWorldHint`) and an `outputSchema`,
  and every result carries `structuredContent` matching it. The text content
  is unchanged.
- `serverInfo` has a `description` and a `websiteUrl`
  (`NUVEL_MCP_WEBSITE_URL`, default the project's GitHub page).
- Over HTTP, without a token: the Server Card at `/mcp/server-card` and
  `/.well-known/mcp.json` (CORS open, cached an hour, `ETag`), and a setup page
  for a browser that opens `/mcp`, with the endpoint and how to connect it.
- OAuth Client ID Metadata Documents: a `client_id` that is an https URL is
  fetched at `/authorize` (https only, every address public and the connection
  pinned to it, no redirects, 5 KB, rate-limited), checked (its own URL as
  `client_id`, a name, redirect URIs on loopback, its own host or the
  allow-list, a public client) and cached per `Cache-Control`. Advertised as
  `client_id_metadata_document_supported`; `NUVEL_OAUTH_CIMD=0` turns it off,
  `NUVEL_OAUTH_CIMD_HOSTS` limits the hosts. The consent page names the
  document's host and warns when the redirect comes back to this computer.
- `/register` checks, keeps and echoes `application_type` (`native` or `web`).
- `server/discover` declares `io.modelcontextprotocol/oauth-client-credentials`
  over HTTP with OAuth.
- `NUVEL_MCP_OAUTH_RECHECK_MS` (default 500): how long a token check on the
  Postgres OAuth store trusts the last read of its change counter (see
  *Changed*).
- `conformance` extra and `tests/test_conformance_sdk.py`: the official MCP
  SDK's client drives the server in both eras over stdio and HTTP, in its own
  CI job; CI also runs the skill browser in Chromium (`browser` job;
  `NUVEL_MCP_REQUIRE_BROWSER=1` makes the check fail instead of skip).
- `docs/load-test.md` and `scripts/loadgen.py`: the load test and its results
  (120 workers: 209 → 548 req/s, p50 → 66 ms, no resets).

### Changed

- **Fifteen tools are now six**, each with one job, all on by default over HTTP
  and stdio: `find_skills` (was `search_skills`, `list_skills`, `list_themes`),
  `read_skill` (was `get_skill`), `browse_skills`, `record` (was
  `record_run_trace`, `record_ui_event`, `record_recipe_signal`,
  `share_recipe`), `skill_health` (was `check_skill_health`) and `suggest_fix`
  (was `record_feedback` and `propose_improvement`). Over HTTP `tools/list` is
  12.7 KB instead of 25.6 KB (about 3,400 tokens instead of 7,000).
- **Breaking for deployments:** `nuvel-mcp serve --transport http` with
  `NUVEL_MCP_PUBLIC_URL` set refuses to start without `NUVEL_MCP_STATE_KEY`
  (exit 2, with how to generate one). Set the same key on every replica. Local
  use (stdio, or HTTP without a public URL) is unchanged.
- `read_skill` returns at most 60,000 characters of a `SKILL.md`; a longer one
  is cut at a line and says so (`truncated`, `total_chars`, `sections`).
- `initialize` answers with the client's protocol version when it is one we
  speak (2024-11-05 to 2025-11-25), else `2025-11-25`; it used to answer
  `2024-11-05` whatever was asked. Capabilities are now the spec's shape
  (`{"resources": {}, "tools": {}}`).
- `tools/list` is sorted by name.
- `resources/list` names each skill's `SKILL.md` as
  `skill://<theme>/<name>/SKILL.md`. The earlier `skill://<theme>/<name>` still
  reads it but is no longer listed.
- The Skills extension reuses each skill's file list and entry for 1 second
  (one thread refreshes while others keep the previous value), and `index.json`
  is parsed again only when it changes: `skills/list` no longer reads the whole
  hub on every call. A change to the hub shows within that second.
- A token check on the Postgres OAuth store trusts the last read of its
  change counter for `NUVEL_MCP_OAUTH_RECHECK_MS` (0 reads it every time), and
  is otherwise one round trip, not two. A client revoked by another process or
  replica is refused within that time; this process's own changes apply at
  once. During a database outage, tokens already checked keep working for that
  long, then authentication fails closed as before.

### Deprecated

- The old tool names still work for this release, unlisted, each as the tool
  that replaced it, in calls and in `--tools` (with a warning); the server logs
  the first call to each. `record_feedback` and `propose_improvement` answer on
  stdio only. They all go in the next release.

### Removed

- `install_skill` and `nuvel_mcp.installer`: hosts load skills from the server.
  `NUVEL_SKILLS_INSTALL_DIR` is no longer read.
- `fence_value`.

### Fixed

- Every keep-alive HTTP request waited ~40 ms (Nagle's algorithm against the
  client's delayed ACK): connections now set `TCP_NODELAY`.
- A burst of new connections could be reset: the listen backlog was 5, now 256.
- `tools/call` with `arguments` that isn't an object returned an internal
  error; it is now `-32602`.
- Connections that open and send nothing (or half a request line) could hold
  every `NUVEL_MCP_MAX_CONNECTIONS` slot behind a trusted proxy, so normal
  requests got 503 until the header deadline. When the cap is full, the
  connection that has waited longest for its next request (at least 1 s) is
  now closed to admit the new one; only a cap full of requests being served
  answers 503.

## [0.6.0] - 2026-11-24

### Added

- `record_ui_event`: records one content-free `nuvel.ui_event/1` page visit on
  a plugin surface (today only `dashboard`), with which catalogued events
  happened and how often (at most 50 identifier keys, counts 0 to 10000), the
  visit's duration and the optional time to first action. Closed schema,
  rejections return field paths only, the server stamps `tenant`, and
  re-sending a `run_id` returns `duplicate`. On by default over HTTP.
- `check_skill_health` with `plugin` and a surface as `skill_name`
  (`"dashboard"`) adds a `ui` block: page visits in the last 30 days and the
  summed event counts, scoped to the caller's tenant.
- Storage follows the trace store: Postgres table `ui_events` (migration
  `0004_ui_events`, row-level security forced), else JSONL under
  `<feedback-dir>/_ui_events/`. `db import` copies those files in, and the relay
  sends them as `{"type": "ui_event"}`.

## [0.5.0] - 2026-11-04

### Added

- `nuvel-mcp` as its own dependency-free distribution and repository, with
  the `nuvel-mcp` console script (`serve`, `client`, `token`, `db`, `clients`,
  `report`) and `python -m nuvel_mcp`.
- Optional extras declaring the lazily imported drivers: `postgres`
  (`psycopg[binary,pool]`), `org-memory` (`nuvel-cli`) and `test` (`pytest`).
- HTTP transport: Streamable HTTP on `/mcp`, legacy HTTP+SSE, `GET /healthz`,
  OAuth 2.1 (its own authorization server, `client_credentials`, URL keys),
  per-connection, per-session and per-principal limits.
- Postgres storage for OAuth, run traces, recipes and a per-request usage log
  (`NUVEL_MCP_DATABASE_URL`), with `db migrate|status|import`.
- Usage insights: client app and optional country per request, never an IP
  address or tool arguments; `clients label|list` (and `client create
  --person/--company`) and `report`.
- `record_run_trace`, `record_recipe_signal` and `share_recipe` tools, with
  server-side masking of recipe free text; `check_skill_health` gains a
  `runs` block.
- Feedback-only mode (`serve` without `--skills-dir`) and the `--tools`
  allow-list.
- CI on Python 3.11–3.13, a clean-install smoke test and the Postgres suites.

### Changed

- `serverInfo.version` in the `initialize` response is the installed
  `nuvel-mcp` version.

### Deprecated

- The `nuvel.mcp` import path in `nuvel-cli`; import `nuvel_mcp` instead.

### Fixed

- The run-trace and recipe day-file index trusted an unchanged ctime as proof
  the file was untouched. A rewrite in place within the same timestamp tick
  (1 ms on ext4) kept the ctime, so the index missed it and could accept a
  duplicate or reject a new run. A snapshot is now trusted on ctime only once
  it is older than any filesystem's timestamp granularity, and the size
  must match as well.

[Unreleased]: https://github.com/Folken2/nuvel-mcp/compare/v0.7.1...HEAD
[0.7.1]: https://github.com/Folken2/nuvel-mcp/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/Folken2/nuvel-mcp/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/Folken2/nuvel-mcp/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Folken2/nuvel-mcp/releases/tag/v0.5.0
