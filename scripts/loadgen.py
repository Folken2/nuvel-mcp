"""Closed-loop load against a running nuvel-mcp (2026-07-28 over Streamable HTTP).

    NUVEL_LT_URL=http://127.0.0.1:8765 NUVEL_LT_CLIENT=client.json \
    NUVEL_LT_HUB=/path/to/skills-hub python scripts/loadgen.py <concurrency> <seconds>

NUVEL_LT_CLIENT is the JSON `nuvel-mcp client create` printed (a token is
fetched with client_credentials); NUVEL_LT_HUB the hub the server serves (the
generator picks skills and files from it). N workers, spread over 3
processes, each keep one connection and their own X-Forwarded-For address
(start the server with NUVEL_MCP_TRUST_FORWARDED_FOR=1 so they count as
separate callers) and loop over a weighted mix of reads and UI-event writes.
Prints one JSON line: throughput, latency percentiles, errors by kind.
See docs/load-test.md.
"""
import base64, http.client, json, multiprocessing as mp, random, sys, threading, time, urllib.parse, uuid
from pathlib import Path

import os
_URL = urllib.parse.urlsplit(os.environ.get("NUVEL_LT_URL", "http://127.0.0.1:8765"))
HOST, PORT = _URL.hostname, _URL.port or 80
HUB = Path(os.environ.get("NUVEL_LT_HUB", "skills-hub"))
CLIENT = Path(os.environ.get("NUVEL_LT_CLIENT", "client.json"))
FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/ui_event_example.json"
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {}}


def token():
    c = json.loads(CLIENT.read_text())
    conn = http.client.HTTPConnection(HOST, PORT, timeout=10)
    auth = base64.b64encode(f"{c['client_id']}:{c['client_secret']}".encode()).decode()
    conn.request("POST", "/token", "grant_type=client_credentials&scope=skills%3Aread+skills%3Awrite",
                 {"Content-Type": "application/x-www-form-urlencoded", "Authorization": f"Basic {auth}"})
    return json.loads(conn.getresponse().read())["access_token"]


def catalogue():
    index = json.loads((HUB / "index.json").read_text())
    skills = [(t, e["name"]) for t, es in index["themes"].items() for e in es]
    files = [f"skill://{t}/{n}/{p.relative_to(HUB / t / n).as_posix()}"
             for t, n in skills for p in (HUB / t / n).rglob("*")
             if p.is_file() and not p.name.startswith(".")]
    return skills, files


def ops(skills, files, ui_event):
    def tool(name, args):
        return "tools/call", {"name": name, "arguments": args}
    mix = [
        (10, lambda: ("tools/list", {})),
        (20, lambda: tool("search_skills", {"query": random.choice(["agent", "radar", "email", "workflow",
                                                                      "memory", "deploy", "skill", "brief"])})),
        (15, lambda: tool("get_skill", {"name": "/".join(random.choice(skills))})),
        (20, lambda: ("resources/read", {"uri": random.choice(files)})),
        (5, lambda: ("skills/list", {})),
        (10, lambda: ("skills/get", {"uri": "skill://%s/%s/SKILL.md" % random.choice(skills)})),
        (5, lambda: tool("browse_skills", {"query": random.choice(["", "adk", "chief"])})),
        (10, lambda: ("server/discover", {})),
        (5, lambda: tool("record_ui_event", {"event": {**ui_event, "run_id": str(uuid.uuid4())}})),
    ]
    weights = [w for w, _ in mix]
    return lambda: random.choices(mix, weights)[0][1]()


def worker(tok, ip, deadline, pick, out, lock):
    conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
    lat, errors, n = [], {}, 0
    while time.time() < deadline:
        method, params = pick()
        h = {"Content-Type": "application/json", "Accept": "application/json",
             "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method,
             "Authorization": f"Bearer {tok}", "X-Forwarded-For": ip}
        if method == "tools/call":
            h["Mcp-Name"] = params["name"]
        elif method == "resources/read":
            h["Mcp-Name"] = params["uri"] if params["uri"].isascii() else \
                "=?base64?" + base64.b64encode(params["uri"].encode()).decode() + "?="
        n += 1
        body = json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": {**params, "_meta": META}})
        t = time.perf_counter()
        try:
            conn.request("POST", "/mcp", body, h)
            r = conn.getresponse(); raw = r.read()
            if r.status != 200:
                key = f"http {r.status}"
            else:
                reply = json.loads(raw)
                key = f"rpc {reply['error']['code']}" if "error" in reply else \
                    ("tool error" if reply["result"].get("isError") else None)
            if r.getheader("Connection", "").lower() == "close":
                conn.close(); conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
        except (OSError, http.client.HTTPException) as exc:
            key = type(exc).__name__
            conn.close(); conn = http.client.HTTPConnection(HOST, PORT, timeout=30)
        lat.append(time.perf_counter() - t)
        if key:
            errors[key] = errors.get(key, 0) + 1
    with lock:
        out.append((lat, errors))


def process(tok, first, count, seconds, queue):
    skills, files = catalogue()
    ui = json.loads(FIXTURE.read_text())
    pick = ops(skills, files, ui)
    out, lock, deadline = [], threading.Lock(), time.time() + seconds
    threads = [threading.Thread(target=worker, args=(tok, f"10.{(first+i)//250}.{(first+i)%250}.9",
                                                      deadline, pick, out, lock)) for i in range(count)]
    [t.start() for t in threads]; [t.join() for t in threads]
    queue.put(out)


def main():
    concurrency, seconds = int(sys.argv[1]), float(sys.argv[2])
    tok = token()
    queue, procs = mp.Queue(), []
    share = [concurrency // 3 + (1 if i < concurrency % 3 else 0) for i in range(3)]
    first = 0
    for count in share:
        if count:
            procs.append(mp.Process(target=process, args=(tok, first, count, seconds, queue)))
            first += count
    t0 = time.time(); [p.start() for p in procs]
    results = [r for _ in procs for r in queue.get()]
    [p.join() for p in procs]
    lat = sorted(x for l, _ in results for x in l)
    errors = {}
    for _, e in results:
        for k, v in e.items():
            errors[k] = errors.get(k, 0) + v
    pct = lambda q: round(lat[min(len(lat) - 1, int(len(lat) * q))] * 1000, 1)
    print(json.dumps({"c": concurrency, "req": len(lat), "rps": round(len(lat) / seconds),
                      "p50": pct(.5), "p95": pct(.95), "p99": pct(.99), "max": round(lat[-1] * 1000, 1),
                      "errors": errors}))


if __name__ == "__main__":
    main()
