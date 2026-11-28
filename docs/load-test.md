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

| workers | before req/s | before p95 | before errors | after req/s | after p50 | after p95 | after p99 | after errors |
|--:|--:|--:|--:|--:|--:|--:|--:|--:|
| 1   | 446 | 3.8 ms   | 0          | 667 | 1.2 ms | 3.0 ms   | 4.3 ms   | 0 |
| 16  | 175 | 607 ms   | 0          | 664 | 14 ms  | 75 ms    | 181 ms   | 0 |
| 64  | 204 | 1150 ms  | 70 resets  | 679 | 45 ms  | 362 ms   | 609 ms   | 0 |
| 120 | 209 | 1760 ms  | 138 resets | 624 | 61 ms  | 996 ms   | 1550 ms  | 0 |

The token-check cache (fix 6) on its own, back to back at 120 workers:
`NUVEL_MCP_OAUTH_RECHECK_MS=0` gave 343 req/s, p50 340 ms, p95 611 ms; the
default 500 gave 548 req/s, p50 66 ms, p95 1.14 s. Median and throughput are
much better and the tail is wider: the per-request database round trip had
been taking one of the pool's 10 connections, which kept at most 10 requests
running Python at once; without it all 120 threads share one core and the
GIL schedules them less fairly. Capping concurrent requests at 8 or 2 narrowed
the tail (p95 0.70 s, 0.51 s) but tripled the median, so it isn't done. At
these levels the load is past one process's capacity anyway: the answer is more
processes or replicas.

A 60 s soak at 64 workers (before fix 6): 21,858 requests, no errors, memory
93 → 106 MB during the run and back to 96 MB after, threads back to 11, every
request in the usage log. The server sits at ~100% CPU from 16 workers.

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

6. **A token check still cost one Postgres round trip.** Fixed: the counter is
   trusted for 500 ms after it was read (`NUVEL_MCP_OAUTH_RECHECK_MS`; 0 reads
   it every time), so a revocation by another process or replica takes up to
   that long to apply; this process's own changes apply at once.
7. **Idle connections could hold every slot behind a proxy.** With
   `NUVEL_MCP_TRUST_FORWARDED_FOR=1` the per-IP cap can't apply before a
   request's headers arrive, so 200 connections that sent half a request line
   filled `NUVEL_MCP_MAX_CONNECTIONS` and normal requests got 503 until the 5 s
   header deadline. Fixed: when the cap is full, the connection that has waited
   longest for a request (1 s or more) is closed to admit the new one; a
   request being served (an SSE stream included) is never closed. Rerun: 503
   for the first half second, then every normal request 200 within 6 ms while
   the 200 idle connections were still open. A client opening more than
   `NUVEL_MCP_MAX_CONNECTIONS` new connections a second can still fill the cap:
   that is the proxy's rate limit to enforce.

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
