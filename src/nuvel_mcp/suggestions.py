"""Skill suggestions from remote callers: what went wrong with a skill and how
to fix it, sent with ``suggest_fix`` over HTTP.

This is the one place the HTTP server keeps a caller's free text besides task
results, so it is fenced the same way:

- **Screened.** A field that holds an email address, a URL, a phone number or a
  long number is refused (the error names the field, never its text). The
  tool asks the model to describe the skill's problem, not the user's data;
  this catches what slips through.
- **Kept for the operator only.** Callers can count their own suggestions
  (``skill_health``) and never read one back. The operator reads them with
  ``nuvel-mcp suggestions list``.
- **Kept 90 days**, then deleted. Never logged, never relayed, never filed
  anywhere automatically. Local files are owner-only.

A record::

    {"suggestion_id", "tenant", "skill", "skill_version", "outcome", "severity",
     "section"?, "what_went_wrong", "suggested_fix"?, "what_worked"?,
     "harness"?, "user_corrected"?, "created_at", "expires_at"}   # epoch seconds
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Protocol

from nuvel_mcp import feedback

TTL_S = 90 * 24 * 3600
DIRNAME = "_suggestions"
ID_RE = re.compile(r"[0-9a-f]{32}")
# Free-text fields and their caps, in characters.
TEXT_FIELDS = {"what_went_wrong": 2000, "suggested_fix": 2000, "what_worked": 1000,
               "section": 200, "harness": 80}

_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_URL = re.compile(r"(?i)\b(?:https?://|ftp://|www\.)\S+")
_PHONE = re.compile(r"\+?\d[\d ().-]{7,}\d")
_LONG_NUMBER = re.compile(r"\d{6,}")


def screen(text: str) -> bool:
    """True when ``text`` holds an email, a URL, a phone number or a long number."""
    return any(p.search(text) for p in (_EMAIL, _URL, _PHONE, _LONG_NUMBER))


def build(args: dict, tenant: str | None, version: str, now: float) -> tuple[dict, list[str]]:
    """The record for ``suggest_fix``'s arguments, or the failing field paths."""
    errors = []
    try:
        skill = feedback.skill_key(args.get("skill_name") if isinstance(args.get("skill_name"), str) else "")
    except ValueError:
        errors.append("/skill_name")
        skill = ""
    for key, allowed in (("outcome", feedback.OUTCOME_VALUES),
                         ("severity", feedback.SEVERITY_VALUES)):
        if not (isinstance(args.get(key), str) and args[key] in allowed):
            errors.append(f"/{key}")
    record = {"suggestion_id": secrets.token_hex(16), "tenant": tenant, "skill": skill,
              "skill_version": version[:80], "outcome": args.get("outcome"),
              "severity": args.get("severity")}
    for key, cap in TEXT_FIELDS.items():
        value = args.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            if key == "what_went_wrong":
                errors.append(f"/{key}")
            continue
        if not isinstance(value, str) or len(value) > cap or screen(value):
            errors.append(f"/{key}")
            continue
        record[key] = value.strip()
    if isinstance(args.get("user_corrected"), bool):
        record["user_corrected"] = args["user_corrected"]
    record.update(created_at=int(now), expires_at=int(now) + TTL_S)
    return record, errors


class SuggestionStore(Protocol):
    def append(self, record: dict) -> None: ...

    def count(self, skill: str, since: float, tenant: str | None) -> dict[str, int]:
        """Suggestions for ``skill`` since ``since`` by severity (one tenant's)."""
        ...

    def list(self, since: float, skill: str | None = None) -> list[dict]:
        """Every tenant's suggestions since ``since``, oldest first (the operator's view)."""
        ...

    def purge(self, now: float) -> int: ...


class LocalSuggestionStore:
    """One JSON file per suggestion under ``{feedback_dir}/_suggestions/``,
    readable by the server's user only."""

    def __init__(self, feedback_dir: str | os.PathLike[str]):
        self.root = Path(feedback_dir) / DIRNAME
        self._lock = threading.Lock()

    def append(self, record: dict) -> None:
        if not ID_RE.fullmatch(record.get("suggestion_id", "")):
            raise ValueError("bad suggestion id")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.root / f"{record['suggestion_id']}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)
        self.purge(time.time())

    def _records(self):
        if not self.root.is_dir():
            return
        for path in self.root.glob("*.json"):
            try:
                yield path, json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue

    def count(self, skill: str, since: float, tenant: str | None) -> dict[str, int]:
        counts: dict[str, int] = {}
        for _, record in self._records():
            if (record.get("skill") == skill and record.get("created_at", 0) >= since
                    and (tenant is None or record.get("tenant") == tenant)):
                counts[record["severity"]] = counts.get(record["severity"], 0) + 1
        return counts

    def list(self, since: float, skill: str | None = None) -> list[dict]:
        found = [r for _, r in self._records() if r.get("created_at", 0) >= since
                 and (skill is None or r.get("skill") == skill)]
        return sorted(found, key=lambda r: (r.get("created_at", 0), r.get("suggestion_id", "")))

    def purge(self, now: float) -> int:
        gone = 0
        with self._lock:
            for path, record in list(self._records()):
                if record.get("expires_at", 0) <= now:
                    path.unlink(missing_ok=True)
                    gone += 1
        return gone
