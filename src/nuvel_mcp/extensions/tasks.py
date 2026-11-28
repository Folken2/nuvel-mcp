"""The Tasks extension (``io.modelcontextprotocol/tasks``, SEP-2663).

A ``tools/call`` of a task tool, from a client that declared the extension on
that request, is answered with ``resultType: "task"`` and a task id instead of
the tool's result; the tool runs on :class:`~nuvel_mcp.tasks.runner.TaskRunner`
and the client polls ``tasks/get`` (or listens for ``notifications/tasks``).
A client that didn't declare it gets the ordinary result: no tool here needs
to be a task.

Every task method needs the extension declared (``-32021``), and a task is
visible only to the tenant that created it: an unknown id, an expired one and
another tenant's all get the same ``-32602``. Modern (2026-07-28) requests
only; the 2025-11-25 tasks were a different, experimental design.
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from datetime import datetime, timezone

from nuvel_mcp.auth import current_principal
from nuvel_mcp.protocol import envelope
from nuvel_mcp.protocol.errors import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    McpError,
)
from nuvel_mcp.protocol.mrtr import InputRequired
from nuvel_mcp.tasks.runner import INTERRUPTED, TaskRunner
from nuvel_mcp.tasks.store import TERMINAL, new_record

IDENTIFIER = "io.modelcontextprotocol/tasks"
POLL_INTERVAL_MS = 1000
PURGE_EVERY_S = 60.0
_NOT_FOUND = "Task not found"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def required() -> McpError:
    return McpError(MISSING_REQUIRED_CLIENT_CAPABILITY, "Missing required client capability",
                    {"requiredCapabilities": {"extensions": {IDENTIFIER: {}}}})


def declared(context: envelope.RequestContext | None) -> bool:
    return context is not None and context.has_extension(IDENTIFIER)


def detailed(record: dict) -> dict:
    """A record as the wire's DetailedTask."""
    task = {
        "taskId": record["task_id"],
        "status": record["status"],
        "createdAt": _iso(record["created_at"]),
        "lastUpdatedAt": _iso(record["updated_at"]),
        "ttlMs": int(round((record["expires_at"] - record["created_at"]) * 1000)),
        "pollIntervalMs": POLL_INTERVAL_MS,
    }
    if record.get("status_message"):
        task["statusMessage"] = record["status_message"]
    if record["status"] == "completed":
        task["result"] = record["result"]
    elif record["status"] == "failed":
        task["error"] = record["error"]
    elif record["status"] == "input_required":
        task["inputRequests"] = record.get("input_requests", {})
    return task


class TasksExtension:
    identifier = IDENTIFIER

    def __init__(self, store_getter, runner: TaskRunner, ttl_s: int):
        self.store = store_getter
        self.runner = runner
        self.ttl_s = ttl_s
        self._last_purge = 0.0
        # task id -> how to (re)run it: (work(answers, state), check_input, on_done).
        # In memory: a task waiting for input that outlives this process can't
        # resume, and its next tasks/update fails it as interrupted.
        self._work: dict[str, tuple] = {}
        self._lock = threading.Lock()

    def settings(self) -> dict:
        return {}

    def methods(self) -> dict:
        return {"tasks/get": self.handle_get, "tasks/update": self.handle_update,
                "tasks/cancel": self.handle_cancel}

    # --- creation --------------------------------------------------------------------

    def _maybe_purge(self, now: float) -> None:
        if now - self._last_purge >= PURGE_EVERY_S:
            self._last_purge = now
            self.store().purge(now)

    def create(self, tool: str, work, on_done=None, check_input=None) -> dict:
        """Start ``work(answers, state)`` as a task; the CreateTaskResult once the
        record is stored. *check_input* vets a tool's input requests (the
        creating client's capabilities) before the task asks for them."""
        now = time.time()
        self._maybe_purge(now)
        record = new_record(uuid.uuid4().hex, current_principal.get(), tool, self.ttl_s,
                            self.runner.run_id, now)
        self.store().create(record)  # durable before the client hears of it
        task_id = record["task_id"]
        with self._lock:
            self._work[task_id] = (work, check_input, on_done)
        self._submit(task_id, {}, None)
        return {"resultType": "task", **detailed(record)}

    def _submit(self, task_id: str, answers: dict, state) -> None:
        work, _, _ = self._work[task_id]
        self.runner.submit(task_id, lambda: work(answers, state),
                           on_done=self._finished, on_input=lambda needed: self._asks(task_id, needed))

    def _finished(self, task_id: str) -> None:
        record = self.store().get(task_id)
        with self._lock:
            entry = self._work.get(task_id)
            if record is None or record["status"] in TERMINAL:
                self._work.pop(task_id, None)
        if entry is not None and entry[2] is not None:
            entry[2](task_id)

    def _asks(self, task_id: str, needed: InputRequired) -> dict:
        """The fields of a task that now waits for input. A tool's request keys
        must be new over the task's life (the extension's rule), and of kinds
        the client declared."""
        _, check_input, _ = self._work[task_id]
        record = self.store().get(task_id) or {}
        if not needed.requests or set(needed.requests) & set(record.get("answered_keys", [])):
            print("task: a tool asked for no input, or reused an answered key",
                  file=sys.stderr, flush=True)
            raise McpError(INTERNAL_ERROR, "Internal error")
        if check_input is not None:
            check_input(needed.requests)
        return {"status": "input_required", "input_requests": needed.requests,
                "tool_state": needed.state, "status_message": "Waiting for input"}

    # --- methods ---------------------------------------------------------------------

    def _own(self, params: dict) -> dict:
        """The caller's task named in *params*, settled; else -32602."""
        context = envelope.current_request.get()
        if context is None:  # a legacy session: there are no tasks there
            raise McpError(METHOD_NOT_FOUND, "Method not found")
        if not declared(context):
            raise required()
        task_id = params.get("taskId")
        record = self.store().get(task_id) if isinstance(task_id, str) else None
        if record is None or record.get("tenant") != current_principal.get():
            raise McpError(INVALID_PARAMS, _NOT_FOUND)
        if record["expires_at"] <= time.time():
            self.store().delete(record["task_id"])
            raise McpError(INVALID_PARAMS, _NOT_FOUND)
        return self.runner.settle(record)

    def get(self, task_id: object, tenant) -> dict | None:
        """*tenant*'s task as a DetailedTask, or None (for subscriptions,
        which poll outside any request)."""
        record = self.store().get(task_id) if isinstance(task_id, str) else None
        if (record is None or record.get("tenant") != tenant
                or record["expires_at"] <= time.time()):
            return None
        return detailed(self.runner.settle(record))

    def handle_get(self, params: dict) -> dict:
        return detailed(self._own(params))

    def handle_update(self, params: dict) -> dict:
        """Answers to a waiting task's input requests. Keys not outstanding are
        ignored (the extension's rule); once every request is answered, the
        tool runs again with all the answers so far and its saved state."""
        record = self._own(params)
        responses = params.get("inputResponses")
        if not isinstance(responses, dict):
            raise McpError(INVALID_PARAMS, "inputResponses must be an object")
        with self._lock:
            record = self.store().get(record["task_id"]) or record
            outstanding = record.get("input_requests") or {}
            if record["status"] != "input_required":
                return {}
            matched = {k: v for k, v in responses.items() if k in outstanding and isinstance(v, dict)}
            if not matched:
                return {}
            now = time.time()
            answers = {**record.get("input_responses", {}), **matched}
            remaining = {k: v for k, v in outstanding.items() if k not in matched}
            fields = {"input_responses": answers, "input_requests": remaining,
                      "answered_keys": [*record.get("answered_keys", []), *matched],
                      "updated_at": now}
            task_id = record["task_id"]
            if not remaining:
                if task_id not in self._work:  # waiting since before this process
                    fields.update(status="failed", error=INTERRUPTED)
                else:
                    fields.update(status="working", status_message="", runner=self.runner.run_id,
                                  heartbeat_at=now)
            self.store().update(task_id, fields)
            if not remaining and task_id in self._work:
                self._submit(task_id, answers, record.get("tool_state"))
        return {}

    def handle_cancel(self, params: dict) -> dict:
        record = self._own(params)
        if record["status"] == "input_required":  # not running: cancelled now
            self.store().update(record["task_id"], {"status": "cancelled", "input_requests": {},
                                                    "updated_at": time.time()})
            with self._lock:
                self._work.pop(record["task_id"], None)
        elif record["status"] not in TERMINAL:
            self.store().update(record["task_id"], {"cancel_requested": True,
                                                    "updated_at": time.time()})
            self.runner.cancel(record["task_id"])
        return {}
