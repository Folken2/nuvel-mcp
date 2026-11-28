"""What ``tools/list`` says about each tool beyond its input: a display title,
behaviour annotations and an output schema.

A host shows the title, uses the annotations to decide what needs the user's
confirmation (``readOnlyHint``, ``destructiveHint``) and checks results
against the output schema, which also tells the model what comes back. Every
tool returns its result as ``structuredContent`` too, so the schema always
has something to check (see ``SkillsMCPServer.handle_tools_call``).

The schemas describe what the handlers in ``server.py`` return, no more:
keys a result always carries are ``required``; keys that only some outcomes
carry are listed but optional. ``tests/test_tool_meta.py`` validates real
results of every tool against them.
"""

from __future__ import annotations

_STR = {"type": "string"}
_INT = {"type": "integer", "minimum": 0}
_BOOL = {"type": "boolean"}
_STRS = {"type": "array", "items": _STR}


def _object(required: dict, optional: dict | None = None, description: str | None = None) -> dict:
    schema: dict = {"type": "object", "properties": {**required, **(optional or {})},
                    "required": sorted(required)}
    if description:
        schema["description"] = description
    return schema


_SKILL_REF = {
    "uri": {**_STR, "description": "skill://<theme>/<name>; read files under it with resources/read."},
    "theme": _STR,
    "name": _STR,
    "description": _STR,
    "author": _STR,
    "version": {**_STR, "description": "The frontmatter version, '' when the skill has none."},
}
_SEARCH_HIT = _object({
    **_SKILL_REF,
    "score": {**_INT, "description": "Rank: higher is a better match."},
    "matched_in": {**_STRS, "description": "Fields the query matched: name, description, theme, author, body."},
}, {"snippet": {**_STR, "description": "Text around the first match in the body."}})
_COUNTS_30D = {"type": "object", "additionalProperties": _INT}
_RUNS = _object({
    "last_30_days": {**_COUNTS_30D, "description": "Runs by outcome."},
    "errors_by_step": {"type": "object", "additionalProperties": _COUNTS_30D,
                       "description": "Error counts by step, then by error class."},
    "total": _INT,
}, description="Run traces recorded for your tenant in the last 30 days.")
_UI = _object({"last_30_days": _object({"visits": _INT, "events": _COUNTS_30D})},
              description="Page visits recorded for this surface in the last 30 days.")
_RECORDED = {"status": {"type": "string", "enum": ["recorded", "duplicate"],
                        "description": "duplicate: the same id was recorded before; nothing changed."}}

_READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
         "openWorldHint": False}
# Telemetry: appends a record; the same id twice is a no-op ("duplicate").
_RECORD = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
           "openWorldHint": False}

TOOL_META: dict[str, dict] = {
    "search_skills": {
        "title": "Search skills",
        "annotations": _READ,
        "outputSchema": _object({
            "query": _STR, "count": _INT,
            "total": {**_INT, "description": "Matches before the limit."},
            "results": {"type": "array", "items": _SEARCH_HIT, "description": "Best first."},
        }),
    },
    "list_skills": {
        "title": "List skills",
        "annotations": _READ,
        "outputSchema": _object({
            "total": _INT, "count": _INT, "offset": _INT,
            "items": {"type": "array", "items": _object(_SKILL_REF)},
        }),
    },
    "list_themes": {
        "title": "List themes",
        "annotations": _READ,
        "outputSchema": _object({
            "count": _INT,
            "themes": {"type": "array", "items": _object(
                {"theme": _STR, "count": _INT, "skills": {**_STRS, "description": "Skill names."}})},
        }),
    },
    "get_skill": {
        "title": "Read a skill",
        "annotations": _READ,
        "outputSchema": _object({
            **_SKILL_REF,
            "metadata": {"type": "object", "description": (
                "The SKILL.md frontmatter, plus template_variables: the {{ placeholders }} "
                "the content expects you to fill.")},
            "content": {**_STR, "description": "SKILL.md, or only the requested section."},
        }, {
            "section": _STR,
            "truncated": {**_BOOL, "description": (
                "content was cut at a line: read the rest one section at a time.")},
            "total_chars": _INT,
            "sections": {**_STRS, "description": "The '## ' headings, for 'section'."},
            "health": {"type": "object", "description": "Feedback summary (local server only)."},
            "resolved_content": {**_STR, "description": "content with placeholders filled from org memory."},
        }),
    },
    "browse_skills": {
        "title": "Browse skills",
        "annotations": _READ,
        "outputSchema": _object({
            "query": _STR, "count": _INT, "total": _INT,
            "skills": {"type": "array", "items": _object(_SKILL_REF, {
                "score": _INT, "matched_in": _STRS, "snippet": _STR,
            }), "description": "Search hits (best first), or the whole catalogue for an empty query."},
        }, {"visits": {"type": "object", "description": "How the view records its visits."}}),
    },
    "audit_hub": {
        "title": "Audit the skills hub",
        "annotations": _READ,
        "outputSchema": _object({
            "total": _INT,
            "published": {**_INT, "description": "Skills the Skills extension publishes."},
            "skills": {"type": "array", "items": _object(
                {"theme": _STR, "name": _STR, "published": _BOOL},
                {"reason": {**_STR, "description": "Why the skill is not published."}})},
        }),
    },
    "fence_value": {
        "title": "Fence a value",
        "annotations": _READ,
        "outputSchema": _object({"value": {**_STR, "description": "The value between fencing markers."},
                                 "source": _STR}),
    },
    "install_skill": {
        "title": "Install a skill",
        # Replaces an existing copy of the skill (after a backup) when confirmed.
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True,
                        "openWorldHint": False},
        "outputSchema": _object({
            "status": {**_STR, "description": "planned (confirm=false), installed, noop (already up to date) or blocked."},
            "skill": _STR, "target": _STR, "target_dir": _STR,
            "files": _INT, "paths": _STRS,
        }, {
            "action": {"type": ["string", "null"]},
            "backup": {"type": ["string", "null"]},
            "error": {"type": ["string", "null"]},
            "uri": _STR, "version": _STR,
        }),
    },
    "check_skill_health": {
        "title": "Check skill health",
        "annotations": _READ,
        "outputSchema": _object({}, {
            "skill": _STR, "plugin": _STR, "runs": _RUNS, "ui": _UI,
            "skill_name": _STR, "total_feedback": _INT, "queued_proposals": _INT,
            "recommendation": _STR,
        }),
    },
    "record_run_trace": {
        "title": "Record a skill run",
        "annotations": _RECORD,
        "outputSchema": _object({**_RECORDED, "run_id": _STR}),
    },
    "record_ui_event": {
        "title": "Record a page visit",
        "annotations": _RECORD,
        "outputSchema": _object({**_RECORDED, "run_id": _STR}),
    },
    "record_recipe_signal": {
        "title": "Record a recipe signal",
        "annotations": _RECORD,
        "outputSchema": _object({**_RECORDED, "signal_id": _STR}),
    },
    "share_recipe": {
        "title": "Share a recipe",
        "annotations": _RECORD,
        "outputSchema": _object({**_RECORDED, "recipe_id": _STR, "version": {"type": "integer"}}, {
            "masked": {**_INT, "description": "Values the server masked."},
            "words": _INT,
            "dropped": {**_STRS, "description": "Fields dropped because they could not be masked."},
        }),
    },
    "record_feedback": {
        "title": "Record skill feedback",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False,
                        "openWorldHint": False},
        "outputSchema": _object({"status": {"type": "string", "enum": ["recorded", "error"]},
                                 "message": _STR}, {"feedback_id": _STR}),
    },
    "propose_improvement": {
        "title": "Propose a skill improvement",
        # Files a GitHub issue or sends it to a relay.
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False,
                        "openWorldHint": True},
        "outputSchema": _object({
            "status": {"type": "string", "enum": ["filed", "relayed", "queued"]},
            "delivery": {"type": "string", "enum": ["github", "relay", "queue"]},
            "message": _STR, "feedback_id": _STR, "title": _STR,
        }, {"current_version": _STR, "issue_url": {"type": ["string", "null"]},
            "issue_number": {"type": ["integer", "null"]}, "id": {}}),
    },
}


def with_meta(tool: dict) -> dict:
    """``tool`` with its title, annotations and output schema."""
    meta = TOOL_META.get(tool["name"])
    return {**tool, **meta} if meta else tool
