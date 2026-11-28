"""Asking a legacy (initialize-era) client for input mid-call.

On 2026-07-28 a handler that needs input raises
:class:`~nuvel_mcp.protocol.mrtr.InputRequired` and the client retries the
call with the answers. A 2025-11-25 session has no retry: there the server
sends the input requests as real requests of its own (``elicitation/create``,
``sampling/createMessage``, ``roots/list``) and waits for the replies. This
module holds what the dispatcher and the transports share for that: the
session's negotiated version and capabilities, the pending :class:`Ask`, and
whether a session can be asked at all.

A handler is written once for both eras: it reads
``envelope.current_request.get()``, whose ``input_responses`` holds every
answer given so far in the call and ``state`` what it last asked to keep.
"""

from __future__ import annotations

import contextvars
import itertools
from dataclasses import dataclass, field

from nuvel_mcp.protocol import envelope, mrtr
from nuvel_mcp.protocol.errors import McpError

# elicitation/create came with 2025-06-18; sampling and roots are older.
_ELICITATION_SINCE = "2025-06-18"
_ORDER = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
_ids = itertools.count(1)


@dataclass
class LegacySession:
    """What a legacy session's initialize said: kept per stdio process or HTTP session."""

    version: str | None = None
    capabilities: dict = field(default_factory=dict)


# The legacy session of the request being handled (set by the transports).
current_session: contextvars.ContextVar[LegacySession | None] = contextvars.ContextVar(
    "nuvel_mcp_legacy_session", default=None)


@dataclass
class Ask:
    """A call waiting on the client: the server's requests out, answers in."""

    msg_id: object
    method: str
    params: dict
    session: LegacySession
    requests: dict           # key -> {"method", "params"}
    state: object = None
    answers: dict = field(default_factory=dict)   # every answer so far, by key
    out: dict = field(default_factory=dict)       # server request id -> key
    failed: bool = False

    def outgoing(self) -> list[dict]:
        """The JSON-RPC requests to send for this round (ids are the server's)."""
        messages = []
        for key, request in self.requests.items():
            request_id = f"nuvel-ask-{next(_ids)}"
            self.out[request_id] = key
            messages.append({"jsonrpc": "2.0", "id": request_id, "method": request["method"],
                             "params": request.get("params") or {}})
        return messages

    def receive(self, message: dict) -> bool:
        """Take one reply; True once every request of the round has one."""
        key = self.out.pop(message.get("id"), None)
        if key is not None:
            result = message.get("result")
            if "error" in message or not isinstance(result, dict):
                self.failed = True
            else:
                self.answers[key] = result
        return not self.out

    def context(self) -> envelope.RequestContext:
        return envelope.RequestContext(version=self.session.version or "",
                                       capabilities=self.session.capabilities,
                                       input_responses=dict(self.answers), state=self.state)


def refusal(session: LegacySession | None, requests: dict) -> str | None:
    """Why *session* can't be asked *requests*, or None when it can."""
    if session is None or session.version is None:
        return "This request needs input from the client, which this session can't give"
    if any(r.get("method") == "elicitation/create" for r in requests.values()):
        version = session.version
        if version not in _ORDER or _ORDER.index(version) < _ORDER.index(_ELICITATION_SINCE):
            return ("This request needs input from the client, which needs protocol "
                    f"version {_ELICITATION_SINCE} or later")
    context = envelope.RequestContext(version=session.version, capabilities=session.capabilities)
    try:
        mrtr.check_capabilities(context, requests)
    except McpError:
        return "This request needs a client capability that was not declared"
    except ValueError:
        return "This request needs an input the server can't ask for"
    return None
