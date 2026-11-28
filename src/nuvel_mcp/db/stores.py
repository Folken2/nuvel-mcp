"""Postgres implementations of the server's stores.

- :class:`PostgresTraceStore` — :class:`nuvel_mcp.traces.TraceStore`
- :class:`PostgresUiEventStore` — :class:`nuvel_mcp.ui_events.UiEventStore`
- :class:`PostgresRecipeStore` — :class:`nuvel_mcp.recipes.RecipeStore`
- :class:`PostgresTaskStore` — :class:`nuvel_mcp.tasks.store.TaskStore`
- :class:`PostgresOAuthStore` — the ``reading()`` / ``transaction()`` contract of
  :class:`nuvel_mcp.oauth.OAuthStore`, so :class:`~nuvel_mcp.oauth.OAuthProvider`
  runs on it unchanged
- :class:`PostgresUsageStore` — :class:`nuvel_mcp.usage.UsageStore`

Callers validate and normalise records before they get here, as with the file
stores; these only map them onto the tables of ``migrations/0001_initial.sql``.
"""

from __future__ import annotations

import math
import contextlib
import copy
import threading
import time
from datetime import datetime, timezone

from nuvel_mcp import traces
from nuvel_mcp.db import Database, redact_dsn
from nuvel_mcp.oauth import OAuthStoreError
from nuvel_mcp.recipes import _PATH_ID_RE
from nuvel_mcp.tasks.store import TASK_ID_RE
from nuvel_mcp.tasks.store import merge as merge_task

#: OAuth store table (as the provider names it) -> SQL table.
OAUTH_TABLES = {
    "clients": "oauth_clients",
    "codes": "oauth_codes",
    "access_tokens": "oauth_access_tokens",
    "refresh_tokens": "oauth_refresh_tokens",
    "url_keys": "oauth_url_keys",
}


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class PostgresTraceStore:
    """``skill_runs``: one row per run, unique per ``(tenant, run_id)``."""

    def __init__(self, db: Database):
        self.db = db
        self._table = db.table("skill_runs")

    def append(self, trace: dict) -> bool:
        plugin, skill = trace["plugin"], trace["skill"]
        if not (traces.IDENTIFIER_RE.fullmatch(plugin["name"])
                and traces.IDENTIFIER_RE.fullmatch(skill["name"])):
            raise ValueError("plugin and skill names must be identifiers")
        row = (
            trace.get("tenant"), trace["run_id"], trace["install_id"],
            plugin["name"], plugin.get("version"), skill["name"], skill.get("version"),
            trace["host"], trace["mode"], traces._parse_started_at(trace["started_at"]),
            trace["duration_s"], trace["outcome"], trace.get("user_corrected"),
            self.db.jsonb(trace),
        )
        with self.db.connection() as conn:
            inserted = conn.execute(
                f"INSERT INTO {self._table} (tenant, run_id, install_id, plugin_name, "
                "plugin_version, skill_name, skill_version, host, mode, started_at, "
                "duration_s, outcome, user_corrected, record) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING id", row).fetchone()
        return inserted is not None

    def query(self, plugin: str, skill: str, since: datetime, tenant: str | None) -> list[dict]:
        if not (isinstance(plugin, str) and isinstance(skill, str)
                and traces.IDENTIFIER_RE.fullmatch(plugin)
                and traces.IDENTIFIER_RE.fullmatch(skill)):
            return []
        sql = (f"SELECT record FROM {self._table} "
               "WHERE plugin_name = %s AND skill_name = %s AND started_at >= %s")
        params: list = [plugin, skill, _utc(since)]
        if tenant is not None:
            sql += " AND tenant = %s"
            params.append(tenant)
        sql += " ORDER BY started_at, id"
        with self.db.connection() as conn:
            return [row[0] for row in conn.execute(sql, params)]


class PostgresUiEventStore:
    """``ui_events``: one row per page visit, unique per ``(tenant, run_id)``."""

    def __init__(self, db: Database):
        self.db = db
        self._table = db.table("ui_events")

    def append(self, event: dict) -> bool:
        plugin = event["plugin"]
        if not (traces.IDENTIFIER_RE.fullmatch(plugin["name"])
                and traces.IDENTIFIER_RE.fullmatch(event["surface"])):
            raise ValueError("plugin and surface names must be identifiers")
        row = (
            event.get("tenant"), event["run_id"], event["install_id"],
            plugin["name"], plugin.get("version"), event["surface"], event["host"],
            traces._parse_started_at(event["started_at"]), event["duration_s"],
            event.get("first_action_s"), self.db.jsonb(event),
        )
        with self.db.connection() as conn:
            inserted = conn.execute(
                f"INSERT INTO {self._table} (tenant, run_id, install_id, plugin_name, "
                "plugin_version, surface, host, started_at, duration_s, first_action_s, "
                "record) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING id", row).fetchone()
        return inserted is not None

    def query(self, plugin: str, surface: str, since: datetime, tenant: str | None) -> list[dict]:
        if not (isinstance(plugin, str) and isinstance(surface, str)
                and traces.IDENTIFIER_RE.fullmatch(plugin)
                and traces.IDENTIFIER_RE.fullmatch(surface)):
            return []
        sql = (f"SELECT record FROM {self._table} "
               "WHERE plugin_name = %s AND surface = %s AND started_at >= %s")
        params: list = [plugin, surface, _utc(since)]
        if tenant is not None:
            sql += " AND tenant = %s"
            params.append(tenant)
        sql += " ORDER BY started_at, id"
        with self.db.connection() as conn:
            return [row[0] for row in conn.execute(sql, params)]


class PostgresSuggestionStore:
    """``suggestions``: one row per suggestion (:mod:`nuvel_mcp.suggestions`),
    deleted once expired."""

    def __init__(self, db: Database):
        self.db = db
        self._table = db.table("suggestions")

    def append(self, record: dict) -> None:
        with self.db.connection() as conn:
            conn.execute(
                f"INSERT INTO {self._table} (suggestion_id, tenant, skill, severity, "
                "created_at, expires_at, record) VALUES "
                "(%s, %s, %s, %s, to_timestamp(%s), to_timestamp(%s), %s)",
                (record["suggestion_id"], record.get("tenant"), record["skill"],
                 record["severity"], record["created_at"], record["expires_at"],
                 self.db.jsonb(record)))
            conn.execute(f"DELETE FROM {self._table} WHERE expires_at <= now()")

    def count(self, skill: str, since: float, tenant: str | None) -> dict[str, int]:
        sql = (f"SELECT severity, count(*) FROM {self._table} "
               "WHERE skill = %s AND created_at >= to_timestamp(%s)")
        params: list = [skill, since]
        if tenant is not None:
            sql += " AND tenant = %s"
            params.append(tenant)
        with self.db.connection() as conn:
            return {row[0]: row[1] for row in conn.execute(sql + " GROUP BY severity", params)}

    def list(self, since: float, skill: str | None = None) -> list[dict]:
        sql = f"SELECT record FROM {self._table} WHERE created_at >= to_timestamp(%s)"
        params: list = [since]
        if skill is not None:
            sql += " AND skill = %s"
            params.append(skill)
        with self.db.connection() as conn:
            return [row[0] for row in conn.execute(sql + " ORDER BY created_at, suggestion_id",
                                                   params)]

    def purge(self, now: float) -> int:
        with self.db.connection() as conn:
            return conn.execute(f"DELETE FROM {self._table} WHERE expires_at <= to_timestamp(%s)",
                                (now,)).rowcount


class PostgresTaskStore:
    """``tasks``: one row per task (:mod:`nuvel_mcp.tasks.store`), deleted once
    expired. Updates lock the row, so concurrent writers on any replica merge
    in turn."""

    def __init__(self, db: Database):
        self.db = db
        self._table = db.table("tasks")

    def create(self, record: dict) -> None:
        with self.db.connection() as conn:
            conn.execute(
                f"INSERT INTO {self._table} (task_id, tenant, expires_at, record) "
                "VALUES (%s, %s, to_timestamp(%s), %s)",
                (record["task_id"], record.get("tenant"), record["expires_at"],
                 self.db.jsonb(record)))

    def get(self, task_id: str) -> dict | None:
        if not TASK_ID_RE.fullmatch(task_id or ""):
            return None
        with self.db.connection() as conn:
            row = conn.execute(f"SELECT record FROM {self._table} WHERE task_id = %s",
                               (task_id,)).fetchone()
        return row[0] if row else None

    def update(self, task_id: str, fields: dict) -> dict | None:
        if not TASK_ID_RE.fullmatch(task_id or ""):
            return None
        with self.db.connection() as conn, conn.transaction():
            row = conn.execute(f"SELECT record FROM {self._table} WHERE task_id = %s FOR UPDATE",
                               (task_id,)).fetchone()
            if row is None:
                return None
            record = merge_task(row[0], fields)
            conn.execute(f"UPDATE {self._table} SET record = %s, expires_at = to_timestamp(%s) "
                         "WHERE task_id = %s",
                         (self.db.jsonb(record), record["expires_at"], task_id))
        return record

    def delete(self, task_id: str) -> None:
        with self.db.connection() as conn:
            conn.execute(f"DELETE FROM {self._table} WHERE task_id = %s", (task_id,))

    def purge(self, now: float) -> int:
        with self.db.connection() as conn:
            return conn.execute(f"DELETE FROM {self._table} WHERE expires_at <= to_timestamp(%s)",
                                (now,)).rowcount


class PostgresRecipeStore:
    """``recipe_signals`` (unique per ``(tenant, signal_id)``) and ``recipes``
    (unique per ``(tenant, recipe_id, version)``)."""

    def __init__(self, db: Database):
        self.db = db
        self._signals = db.table("recipe_signals")
        self._recipes = db.table("recipes")

    def append_signal(self, signal: dict) -> bool:
        row = (
            signal.get("tenant"), signal["signal_id"], signal["recipe_id"],
            signal["install_id"], signal["plugin"]["name"], signal["category"],
            # recipe_signal/2 carries the lifecycle status where /1 had an event;
            # the column keeps its 0001 name and holds whichever the signal has.
            signal.get("status") or signal["event"],
            traces._parse_started_at(signal["at"]), signal["uses"],
            signal["successes"], signal["corrections"], self.db.jsonb(signal),
        )
        with self.db.connection() as conn:
            inserted = conn.execute(
                f"INSERT INTO {self._signals} (tenant, signal_id, recipe_id, install_id, "
                "plugin_name, category, event, at, uses, successes, corrections, record) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING id", row).fetchone()
        return inserted is not None

    def put_recipe(self, recipe: dict) -> bool:
        recipe_id, version = recipe["recipe_id"], recipe["version"]
        if not (isinstance(recipe_id, str) and _PATH_ID_RE.fullmatch(recipe_id)
                and isinstance(version, int) and not isinstance(version, bool)):
            raise ValueError("recipe_id and version are not storable")
        row = (
            recipe.get("tenant"), recipe_id, version, recipe["install_id"],
            recipe["plugin"]["name"], recipe["category"], recipe["language"],
            self.db.jsonb(recipe),
        )
        with self.db.connection() as conn:
            inserted = conn.execute(
                f"INSERT INTO {self._recipes} (tenant, recipe_id, version, install_id, "
                "plugin_name, category, language, record) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING id", row).fetchone()
        return inserted is not None


class PostgresUsageStore:
    """``usage_events``: one batched insert per :meth:`record_batch`."""

    def __init__(self, db: Database):
        self.db = db
        self._table = db.table("usage_events")

    def record_batch(self, events: list[dict]) -> None:
        rows = [(e["at"], e.get("tenant"), e["transport"], e["method"], e.get("tool"),
                 e["outcome"], e.get("error_code"), e["duration_ms"], e.get("client_name"),
                 e.get("client_version"), e.get("protocol_version"), e.get("country"))
                for e in events]
        with self.db.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    f"INSERT INTO {self._table} (at, tenant, transport, method, tool, "
                    "outcome, error_code, duration_ms, client_name, client_version, "
                    "protocol_version, country) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    rows)


class PostgresOAuthStore:
    """The OAuth store in five tables plus the ``oauth_state`` change counter.

    The provider works on a dict of tables, as with the file store:

    - ``reading()`` costs at most one round trip (the counter); the in-process
      snapshot is reused while it is unchanged, and the counter itself is
      trusted for ``recheck_s`` after it was last read (0 reads it every
      time). A write from this process is seen at once; one from another
      process or machine (a CLI ``client revoke``, another replica) within
      ``recheck_s``. A stale snapshot is reloaded in one REPEATABLE READ
      transaction, so it is consistent across the five tables.
    - ``transaction()`` locks the counter row ``FOR UPDATE`` (writers queue
      across replicas), yields a copy, then writes only the rows that changed,
      bumps the counter and commits. An exception rolls it all back.

    Database failures surface as :class:`OAuthStoreError`, so authentication
    fails closed exactly as with an unreadable file.
    """

    def __init__(self, db: Database, recheck_s: float = 0.5):
        self.db = db
        self.recheck_s = recheck_s
        self.path = db.describe()  # shown where the file store shows its path
        self._state = db.table("oauth_state")
        self._lock = threading.RLock()
        # (data, version) as ONE attribute: a reader takes it in a single load,
        # so it can never pair one version's data with another's counter.
        self._cached: tuple[dict, int] | None = None
        self._checked_at = -math.inf  # monotonic time the counter last matched

    def _load(self, conn) -> dict:
        data: dict = {"version": 1}
        for key, table in OAUTH_TABLES.items():
            data[key] = {row[0]: row[1] for row in conn.execute(
                f"SELECT id, record FROM {self.db.table(table)}")}
        return data

    def _counter(self, conn, *, lock: bool = False) -> int:
        sql = f"SELECT version FROM {self._state} WHERE id = 1"
        row = conn.execute(sql + (" FOR UPDATE" if lock else "")).fetchone()
        if row is None:
            raise OAuthStoreError("OAuth store is not initialised (run nuvel-mcp db migrate)")
        return row[0]

    @contextlib.contextmanager
    def _errors(self):
        # Driver errors (pool timeouts included) only: the provider's own
        # errors raised inside a transaction must pass through unchanged.
        try:
            yield
        except self.db.driver_error as exc:
            raise OAuthStoreError(
                redact_dsn(f"OAuth store unavailable ({self.path}): {type(exc).__name__}: {exc}")
            ) from None

    def _snapshot(self) -> dict:
        # Within recheck_s of the last check: no round trip at all. Then the
        # common case is one: the counter, unchanged. Only a reload needs the
        # REPEATABLE READ transaction (consistent tables).
        cached = self._cached
        if cached is not None and time.monotonic() - self._checked_at < self.recheck_s:
            return cached[0]
        with self._errors(), self.db.connection() as conn:
            checked = time.monotonic()
            version = self._counter(conn)
            cached = self._cached
            if cached is not None and cached[1] == version:
                self._checked_at = max(self._checked_at, checked)
                return cached[0]
        with self._errors(), self.db.connection() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            checked = time.monotonic()
            version = self._counter(conn)
            data = self._load(conn)
        self._remember(data, version, checked)
        return data

    def _remember(self, data: dict, version: int, checked: float) -> None:
        # Only ever move the cache forward: a slow reader or writer finishing
        # late must not replace a newer snapshot with an older one. ``checked``
        # is when ``version`` was read, so the recheck window never outlasts it.
        with self._lock:
            cached = self._cached
            if cached is None or version >= cached[1]:
                self._cached = (data, version)
                self._checked_at = max(self._checked_at, checked)

    @contextlib.contextmanager
    def reading(self):
        """Yield the current data (read-only)."""
        yield self._snapshot()

    @contextlib.contextmanager
    def transaction(self):
        """Yield a mutable copy; only changed rows are written, and only if the
        block succeeds."""
        with self._lock, self._errors(), self.db.connection() as conn:
            checked = time.monotonic()
            version = self._counter(conn, lock=True)
            cached = self._cached
            if cached is not None and cached[1] == version:
                base = cached[0]
            else:
                base = self._load(conn)
            data = copy.deepcopy(base)
            yield data
            if self._write_changes(conn, base, data):
                version = conn.execute(
                    f"UPDATE {self._state} SET version = version + 1 WHERE id = 1 "
                    "RETURNING version").fetchone()[0]
            # The commit happens when the connection block exits.
            committed = (data, version)
        self._remember(*committed, checked)

    def _write_changes(self, conn, base: dict, data: dict) -> bool:
        changed = False
        for key, table in OAUTH_TABLES.items():
            before, after = base.get(key, {}), data.get(key, {})
            gone = [k for k in before if k not in after]
            upserts = [(k, rec.get("client_id") if isinstance(rec, dict) else None,
                        self.db.jsonb(rec))
                       for k, rec in after.items() if before.get(k) != rec]
            if gone:
                conn.execute(f"DELETE FROM {self.db.table(table)} WHERE id = ANY(%s)", (gone,))
            if upserts:
                with conn.cursor() as cur:
                    cur.executemany(
                        f"INSERT INTO {self.db.table(table)} (id, client_id, record) "
                        "VALUES (%s, %s, %s) ON CONFLICT (id) DO UPDATE SET "
                        "client_id = EXCLUDED.client_id, record = EXCLUDED.record, "
                        "updated_at = now()", upserts)
            changed = changed or bool(gone or upserts)
        return changed
