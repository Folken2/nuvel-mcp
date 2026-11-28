# Load test (2026-11-28)

How nuvel-mcp behaved under load, what that found, and how to run it again.

## Setup

- One `nuvel-mcp serve --transport http` process on a 4-core, 15 GB machine,
  with OAuth (`NUVEL_OAUTH_LOGIN=none`, a `client_credentials` token), Postgres 16
  storage (`NUVEL_MCP_DATABASE_URL`, usage log on) and
  `NUVEL_MCP_TRUST_FORWARDED_FOR=1`, so each load worker is a separate caller.
- A hub of 31 skills, 233 files: the chief-of-staff bundle built by
  `nuvel-plugins/scripts/bundle.py`, plus the ADK, Hermes and Claude Agent SDK
  skills of the `nuvel` repository.
- `scripts/loadgen.py`: N workers, each on one keep-alive connection, looping over
  `tools/list` 10%, `search_skills` 20%, `get_skill` 15%, `resources/read` 20%,
  `skills/list` 5%, `skills/get` 10%, `browse_skills` 5%, `server/discover` 10%,
  `record_ui_event` 5% (a Postgres write). The load generator shares the machine.

## Results

Before is the code as of `53de066` with only the first fix (`TCP_NODELAY`)
applied, since without it every keep-alive request took about 44 ms and that
would have hidden everything else; after adds the other fixes. 15 s per level.

| workers | before req/s | before p95 | before errors | after req/s | after p95 | after p99 | after errors |
|--:|--:|--:|--:|--:|--:|--:|--:|
| 1   | 446 | 3.8 ms   | 0   | 517 | 3.1 ms | 4.1 ms | 0 |
| 4   | 161 | 186 ms   | 0   | 363 | 21 ms  | 47 ms  | 0 |
| 16  | 175 | 607 ms   | 0   | 393 | 79 ms  | 160 ms | 0 |
| 64  | 204 | 1150 ms  | 70 resets  | 381 | 278 ms | 332 ms | 0 |
| 120 | 209 | 1760 ms  | 138 resets | 397 | 503 ms | 618 ms | 0 |

A 60 s soak at 64 workers: 21,858 requests, no errors, memory 93 → 106 MB during
the run and back to 96 MB after, threads back to 11, every request in the usage log.
The ceiling now is one Python process on one core (the server sits at ~100% CPU
from 16 workers): more throughput means more processes or replicas.

## What it found

1. **~40 ms on every keep-alive request.** A response went out as headers then
   body, and with Nagle's algorithm on the body waited for the client's delayed
   ACK. Fixed: `TCP_NODELAY` on accepted connections (44 → 1.3 ms p50).
2. **Connection resets under bursts.** socketserver's listen backlog is 5. Fixed:
   256.
3. **`skills/list` read the whole hub on every call** (5% of requests, 39% of
   server time), and every file read walked its skill's folder. Fixed: file lists
   and entries are reused for 1 s (`HUB_CACHE_S`), refreshed by one thread while
   the others keep the previous value; `index.json` is parsed again only when it
   changes.
4. **Two Postgres round trips per token check.** Fixed: one (the change counter);
   the consistent reload runs only when the counter moved.
5. **`tools/call` with non-object `arguments` was an internal error.** Fixed:
   `-32602`.

Not fixed here (decisions):

- **Idle connections can hold every slot when behind a proxy.** With
  `NUVEL_MCP_TRUST_FORWARDED_FOR=1` the per-IP cap can't apply before a request's
  headers arrive, so 200 connections that send nothing fill `NUVEL_MCP_MAX_CONNECTIONS`
  and normal requests get 503 until the 5 s header deadline frees them. A proxy
  that buffers whole requests (most do) never forwards such connections.
- **A token check still costs one Postgres round trip,** so revocation is seen at
  once on every replica. Caching the counter for a fraction of a second would
  remove most of it, at the price of that delay.

Also checked, with nothing to fix: every tool and every skill over HTTP (233 files
read back to their digests, `skills/get` equal to `skills/list`, every skill first
in a search for its own name, `audit_hub` as a task equal to the direct call,
tenant isolation of tasks, a `subscriptions/listen` notification 0.45 s after a
file change); 3,000 malformed and hostile requests (no 5xx, server healthy
throughout); 60 `audit_hub` tasks at once (all completed in 0.5 s).

## Run it again

```bash
nuvel-mcp client create --name load > client.json
NUVEL_MCP_TRUST_FORWARDED_FOR=1 NUVEL_OAUTH_LOGIN=none \
  nuvel-mcp serve --transport http --port 8765 --skills-dir /path/to/hub &
for c in 1 4 16 64 120; do
  NUVEL_LT_URL=http://127.0.0.1:8765 NUVEL_LT_CLIENT=client.json \
  NUVEL_LT_HUB=/path/to/hub python scripts/loadgen.py $c 15
done
```
