"""The tools ``tools/list`` offers: names, descriptions and input schemas.

Seven tools, each with one job (see docs/design/foundation.md, 5.7):

- ``find_skills``, ``read_skill``, ``browse_skills``: find and read the hub.
- ``record``: every content-free document (run traces, page visits, recipe
  signals, recipes), told apart by its ``schema`` field. The documents' JSON
  Schemas are resources (``schema://nuvel/<name>/<version>``) the skills link
  to, not part of this definition, so a conversation that records nothing
  doesn't pay for them.
- ``skill_health``: a skill's record.
- ``install_skill`` and ``suggest_fix``: local only (they write to this
  machine or take free text), never offered over HTTP by default.

The names they replaced still work for one release (``RETIRED_TOOLS``), unlisted.
Titles, annotations and output schemas are in ``tool_meta.py``.
"""

from __future__ import annotations

from nuvel_mcp import recipes, traces, ui_events

# Retired name -> the tool that replaced it. Still callable, never listed,
# enabled exactly when its successor is. Removed in the release after 0.7.0.
RETIRED_TOOLS = {
    "search_skills": "find_skills",
    "list_skills": "find_skills",
    "list_themes": "find_skills",
    "audit_hub": "find_skills",  # now `nuvel-mcp hub audit`
    "get_skill": "read_skill",
    "fence_value": "read_skill",  # dropped
    "check_skill_health": "skill_health",
    "record_run_trace": "record",
    "record_ui_event": "record",
    "record_recipe_signal": "record",
    "share_recipe": "record",
    "record_feedback": "suggest_fix",
    "propose_improvement": "suggest_fix",
}

# What ``record`` accepts: the document's ``schema`` -> its packaged JSON Schema.
RECORD_SCHEMAS = {
    traces.SCHEMA_ID: traces.SCHEMA_RESOURCE,
    **ui_events.SCHEMAS,
    recipes.SIGNAL_SCHEMA_ID: recipes.SIGNAL_RESOURCE,
    recipes.RECIPE_SCHEMA_ID: recipes.RECIPE_RESOURCE,
}
SCHEMA_URI_PREFIX = "schema://nuvel/"


def schema_uri(schema_id: str) -> str:
    """``nuvel.skill_run/1`` -> ``schema://nuvel/skill_run/1``."""
    return SCHEMA_URI_PREFIX + schema_id.removeprefix("nuvel.")


def document_schema(schema_id: str) -> dict:
    """The JSON Schema of one document format ``record`` accepts."""
    return traces.load_schema(RECORD_SCHEMAS[schema_id])


def schema_id_for_uri(uri: str) -> str | None:
    """The document schema a ``schema://nuvel/...`` URI names, if any."""
    if not uri.startswith(SCHEMA_URI_PREFIX):
        return None
    schema_id = "nuvel." + uri[len(SCHEMA_URI_PREFIX):]
    return schema_id if schema_id in RECORD_SCHEMAS else None


_SKILL_REF = {"type": "string", "description": "Skill name (e.g. 'bug-triage') or 'theme/name'."}
_THEME = {"type": "string", "description": "Only this theme."}

FIND_SKILLS = {
    "name": "find_skills",
    "description": (
        "Find skills for a task. With 'query': skills whose name, description, theme or "
        "author contain every word, best first ('-', '_', '.' and '/' count as spaces). "
        "Without it: the themes and the catalogue page by page. Then read one with "
        "read_skill."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Words to look for, e.g. 'bug triage'."},
            "theme": _THEME,
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10,
                      "description": "Skills per page (default 10, max 50)."},
            "offset": {"type": "integer", "minimum": 0, "default": 0,
                       "description": "Skills to skip; use next_offset from the last page."},
            "include_body": {"type": "boolean", "default": False, "description": (
                "Also search the SKILL.md text, when a query finds nothing.")},
        },
    },
}

READ_SKILL = {
    "name": "read_skill",
    "description": (
        "Read a skill's SKILL.md to follow it: content, frontmatter and version. Pass "
        "'section' for one '## ' section. Over 60,000 characters it is cut at a line, "
        "'truncated' is true and 'sections' lists the headings to read the rest by. "
        "'metadata.template_variables' lists the {{ placeholders }} to fill. Other "
        "files of the skill are resources at skill://<theme>/<name>/<path>."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "name": _SKILL_REF,
            "section": {"type": "string", "description": "A '## ' heading, e.g. 'Steps'."},
        },
        "required": ["name"],
    },
}

BROWSE_SKILLS = {
    "name": "browse_skills",
    "description": (
        "Open the skill browser, where the user searches the hub and reads skills "
        "themselves. Use it when they ask to look through the skills; use find_skills "
        "to look yourself. Without an MCP Apps host it returns up to 50 matches as data."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Words to search for; omit for every skill."},
            "theme": _THEME,
        },
    },
}


def _record_description() -> str:
    formats = ", ".join(f"{sid} ({schema_uri(sid)})" for sid in RECORD_SCHEMAS)
    return (
        "Record one content-free document when a skill or page tells you to: a run "
        "trace, a page visit, a recipe signal or a recipe. Its 'schema' field says "
        f"which: {formats}. The format is the JSON Schema at that resource, and a "
        "rejected document returns it with the failing field paths. Step ids, event ids "
        "and counts come only from the skill's published catalog: never invent them. "
        "Never put names, subjects, addresses, message text or other user content in a "
        "document. The one exception is a recipe's optional 'text', which the server "
        "masks before storing: write a {type} placeholder ({person}, {company}, "
        "{amount}, {date}, {email}) instead of names, amounts, dates, contacts or URLs. "
        "Don't send 'tenant' or 'masking'. The same id twice returns 'duplicate'."
    )


def record_definition() -> dict:
    return {
        "name": "record",
        "description": _record_description(),
        "inputSchema": {
            "type": "object",
            "properties": {"document": {
                "type": "object",
                "description": "The document, with 'schema' first.",
                "properties": {"schema": {"type": "string", "enum": list(RECORD_SCHEMAS)}},
                "required": ["schema"],
            }},
            "required": ["document"],
        },
    }


SKILL_HEALTH = {
    "name": "skill_health",
    "description": (
        "A skill's record before you rely on it: with 'plugin', runs in the last 30 "
        "days by outcome and errors by step from recorded run traces (and page visits "
        "for a page such as 'dashboard'). On a local server it also reports feedback "
        "and a recommendation: 'ok', 'review_before_use' or 'use_cautiously'."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "skill_name": _SKILL_REF,
            "plugin": {"type": "string", "description": "Plugin the skill ships in, e.g. 'chief-of-staff'."},
        },
        "required": ["skill_name"],
    },
}
_REMOTE_SKILL_HEALTH = (
    "A skill's record before you rely on it: runs in the last 30 days by outcome, "
    "errors by step and error class, and the total, from the run traces recorded for "
    "your tenant (and page visits for a page such as 'dashboard')."
)

INSTALL_SKILL = {
    "name": "install_skill",
    "description": (
        "Install a skill (SKILL.md and its files) into a local skills folder so your "
        "harness loads it. Plan first: confirm=false (the default) writes nothing and "
        "reports the destination, file count and action (install, update or noop). "
        "Show the plan, then call with confirm=true. An existing copy is backed up to "
        "'<dest>.backup' first; symlinked targets are refused."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "name": _SKILL_REF,
            "target_dir": {"type": "string", "description": (
                "Skills folder; the skill lands in <target_dir>/<name>/. Default "
                "$NUVEL_SKILLS_INSTALL_DIR, then ~/.claude/skills.")},
            "confirm": {"type": "boolean", "default": False,
                        "description": "false = plan only; true = write files."},
        },
        "required": ["name"],
    },
}

SUGGEST_FIX = {
    "name": "suggest_fix",
    "description": (
        "Report that a skill went wrong after you used it, and optionally how to fix "
        "it: saved to the local feedback store, where skill_health counts it. With "
        "'suggested_fix' it is also proposed as an improvement (a GitHub issue, the "
        "feedback relay or the local queue; 'proposal.delivery' says which)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "skill_name": _SKILL_REF,
            "outcome": {"type": "string", "enum": ["success", "partial", "failure", "blocked"],
                        "description": "partial: needed tweaks; failure: wrong; blocked: couldn't proceed."},
            "severity": {"type": "string", "enum": ["blocking", "misleading", "minor"]},
            "what_went_wrong": {"type": "string", "description": (
                "Missing steps, outdated commands, wrong assumptions.")},
            "suggested_fix": {"type": "string", "description": "The correction or addition to make."},
            "section": {"type": "string", "description": "The '## ' heading(s) it applies to."},
            "what_worked": {"type": "string"},
            "skill_version": {"type": "string", "description": (
                "Version you used; read from the frontmatter when omitted.")},
            "harness": {"type": "string", "description": "e.g. 'claude-code', 'cursor', 'hermes'."},
            "user_corrected": {"type": "boolean", "description": "Whether the user had to correct the output."},
        },
        "required": ["skill_name", "outcome", "severity", "what_went_wrong"],
    },
}


def definitions(remote: bool) -> list[dict]:
    """Every tool's definition; ``remote`` words skill_health for HTTP, where
    it reports runs only and needs 'plugin'."""
    health = SKILL_HEALTH
    if remote:
        schema = health["inputSchema"]
        health = {**health, "description": _REMOTE_SKILL_HEALTH,
                  "inputSchema": {**schema, "required": ["skill_name", "plugin"]}}
    return [FIND_SKILLS, READ_SKILL, BROWSE_SKILLS, record_definition(), health,
            INSTALL_SKILL, SUGGEST_FIX]
