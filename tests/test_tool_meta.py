"""Every tool has a title, behaviour annotations and an output schema, and its
real results match that schema (checked with ``jsonschema``, independent of
the server's own validator)."""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path

import jsonschema
import pytest

from _mcp_http_helpers import isolate_env, make_hub
from nuvel_mcp import tool_meta
from nuvel_mcp.server import FEEDBACK_TOOLS, HUB_TOOLS, SkillsMCPServer
from nuvel_mcp.skills_loader import SkillsLoader
from test_recipe_tools import SIGNAL, STRUCTURE

FIXTURES = Path(__file__).parent / "fixtures"
ANNOTATIONS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


@pytest.fixture
def mcp(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    return SkillsMCPServer(SkillsLoader.from_base(make_hub(tmp_path / "hub")),
                           feedback_dir=tmp_path / "feedback")


def _listed(server) -> dict:
    reply = server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    return {t["name"]: t for t in reply["result"]["tools"]}


def _call(server, name, arguments) -> dict:
    reply = server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": name, "arguments": arguments}})
    return reply["result"]


def test_every_tool_has_a_title_annotations_and_an_output_schema(mcp):
    tools = _listed(mcp)
    assert set(tools) == HUB_TOOLS | FEEDBACK_TOOLS == set(tool_meta.TOOL_META)
    for name, tool in tools.items():
        assert tool["title"] and tool["title"] != name, name
        assert set(tool["annotations"]) == set(ANNOTATIONS), name
        assert all(isinstance(tool["annotations"][k], bool) for k in ANNOTATIONS), name
        schema = tool["outputSchema"]
        assert schema["type"] == "object", name  # the spec requires an object
        jsonschema.Draft202012Validator.check_schema(schema)


def test_read_only_tools_are_exactly_the_ones_that_write_nothing(mcp):
    tools = _listed(mcp)
    assert {n for n, t in tools.items() if t["annotations"]["readOnlyHint"]} == {
        "find_skills", "read_skill", "browse_skills", "skill_health"}
    assert {n for n, t in tools.items() if t["annotations"]["destructiveHint"]} == {
        "install_skill"}


def _uuid() -> str:
    return str(uuid.uuid4())


def _documents() -> list[dict]:
    trace = json.loads((FIXTURES / "skill_run_example.json").read_text())
    event = json.loads((FIXTURES / "ui_event_example.json").read_text())
    signal = {**copy.deepcopy(SIGNAL), "signal_id": _uuid()}
    recipe = {**copy.deepcopy(STRUCTURE), "recipe_id": _uuid()}
    return [trace, event, signal, recipe]


def _calls(tmp_path) -> list[tuple[str, dict]]:
    target = str(tmp_path / "installed")
    trace, event, signal, recipe = _documents()
    return [
        ("find_skills", {}),
        ("find_skills", {"limit": 1, "offset": 1}),
        ("find_skills", {"theme": "hr"}),
        ("find_skills", {"query": "rollback"}),
        ("find_skills", {"query": "checklist", "include_body": True}),
        ("find_skills", {"query": "nothing-matches-this"}),
        ("read_skill", {"name": "rollback"}),
        ("browse_skills", {"query": ""}),
        ("install_skill", {"name": "rollback", "target_dir": target}),
        ("install_skill", {"name": "rollback", "target_dir": target, "confirm": True}),
        ("install_skill", {"name": "rollback", "target_dir": target, "confirm": True}),
        ("skill_health", {"skill_name": "rollback"}),
        ("skill_health", {"skill_name": "rollback", "plugin": "chief-of-staff"}),
        ("record", {"document": trace}),
        ("record", {"document": trace}),  # duplicate
        ("record", {"document": event}),
        ("record", {"document": signal}),
        ("record", {"document": signal}),
        ("record", {"document": recipe}),
        ("suggest_fix", {"skill_name": "rollback", "outcome": "partial", "severity": "minor",
                         "what_went_wrong": "step 3 was out of date"}),
        ("suggest_fix", {"skill_name": "rollback", "outcome": "failure", "severity": "blocking",
                         "what_went_wrong": "outdated", "suggested_fix": "update step 3",
                         "section": "Steps", "user_corrected": True}),
    ]


def test_every_result_matches_its_output_schema(mcp, tmp_path):
    tools = _listed(mcp)
    seen = set()
    for name, arguments in _calls(tmp_path):
        result = _call(mcp, name, arguments)
        assert result["isError"] is False, (name, result)
        structured = result["structuredContent"]
        assert json.loads(result["content"][0]["text"]) == structured
        errors = sorted(jsonschema.Draft202012Validator(tools[name]["outputSchema"])
                        .iter_errors(structured), key=str)
        assert not errors, (name, [e.message for e in errors])
        seen.add(name)
    assert seen == set(tools)


def test_remote_results_match_too(mcp):
    mcp.enable_remote_mode()
    tools = _listed(mcp)
    result = _call(mcp, "skill_health", {"skill_name": "rollback", "plugin": "chief-of-staff"})
    jsonschema.validate(result["structuredContent"], tools["skill_health"]["outputSchema"])
    result = _call(mcp, "read_skill", {"name": "rollback"})
    jsonschema.validate(result["structuredContent"], tools["read_skill"]["outputSchema"])
    assert "health" not in result["structuredContent"]


def test_a_rejected_call_carries_no_structured_content(mcp):
    result = _call(mcp, "record", {"document": {"schema": "nope"}})
    assert result["isError"] is True and "structuredContent" not in result


# --- find_skills --------------------------------------------------------------


def test_find_without_a_query_lists_themes_then_pages(mcp):
    first = _call(mcp, "find_skills", {"limit": 2})["structuredContent"]
    assert first["query"] == "" and first["total"] == 3 and first["count"] == 2
    assert first["themes"] == [{"theme": "hr", "count": 1},
                               {"theme": "software-development", "count": 2}]
    assert first["next_offset"] == 2
    rest = _call(mcp, "find_skills", {"limit": 2, "offset": 2})["structuredContent"]
    assert "themes" not in rest and "next_offset" not in rest and rest["count"] == 1
    names = [s["name"] for s in first["skills"] + rest["skills"]]
    assert sorted(names) == ["installer-transaction-design", "onboarding", "rollback"]


def test_find_with_a_query_ranks_and_pages(mcp):
    found = _call(mcp, "find_skills", {"query": "rollback"})["structuredContent"]
    assert found["skills"][0]["name"] == "rollback" and found["skills"][0]["score"] == 100
    assert "themes" not in found
    paged = _call(mcp, "find_skills", {"query": "o", "limit": 1, "offset": 1})["structuredContent"]
    assert paged["offset"] == 1 and paged["count"] == 1


# --- record -------------------------------------------------------------------


def test_record_routes_each_document_to_its_store(mcp, tmp_path):
    trace, event, signal, recipe = _documents()
    replies = [_call(mcp, "record", {"document": d})["structuredContent"] for d in _documents()]
    assert [r["schema"] for r in replies] == [
        "nuvel.skill_run/1", "nuvel.ui_event/1", "nuvel.recipe_signal/2", "nuvel.recipe/3"]
    assert all(r["status"] == "recorded" for r in replies)
    assert replies[0]["run_id"] == trace["run_id"] and replies[3]["recipe_id"]
    stored = {p.relative_to(tmp_path / "feedback").parts[0]
              for p in (tmp_path / "feedback").rglob("*") if p.is_file()}
    assert {"_runs", "_ui_events", "_recipes"} <= stored


def test_a_rejected_document_comes_back_with_its_schema(mcp):
    trace = _documents()[0]
    del trace["run_id"]
    result = _call(mcp, "record", {"document": trace})
    assert result["isError"] is True
    body = json.loads(result["content"][0]["text"])
    assert body["status"] == "rejected" and body["errors"]
    assert body["schema"]["properties"]["schema"]["const"] == "nuvel.skill_run/1"
    unknown = json.loads(_call(mcp, "record", {"document": {"schema": "nuvel.other/1"}})
                         ["content"][0]["text"])
    assert unknown["errors"] == ["/document/schema"]
    assert "nuvel.skill_run/1" in unknown["schemas"]
    for bad in (None, [], "x"):
        assert _call(mcp, "record", {"document": bad})["isError"] is True


def test_document_schemas_are_resources(mcp):
    tools = _listed(mcp)
    for sid in tools["record"]["inputSchema"]["properties"]["document"]["properties"]["schema"]["enum"]:
        uri = "schema://nuvel/" + sid.removeprefix("nuvel.")
        assert uri in tools["record"]["description"]
        reply = mcp.dispatch({"jsonrpc": "2.0", "id": 1, "method": "resources/read",
                              "params": {"uri": uri}})
        content = reply["result"]["contents"][0]
        assert content["mimeType"] == "application/schema+json"
        jsonschema.Draft202012Validator.check_schema(json.loads(content["text"]))


# --- suggest_fix --------------------------------------------------------------


def test_suggest_fix_records_and_with_a_fix_proposes(mcp, tmp_path):
    only = _call(mcp, "suggest_fix", {"skill_name": "rollback", "outcome": "partial",
                                      "severity": "minor", "what_went_wrong": "x"})
    assert "proposal" not in only["structuredContent"]
    both = _call(mcp, "suggest_fix", {"skill_name": "rollback", "outcome": "partial",
                                      "severity": "minor", "what_went_wrong": "x",
                                      "suggested_fix": "y"})["structuredContent"]
    assert both["proposal"]["delivery"] == "queue"
    health = _call(mcp, "skill_health", {"skill_name": "rollback"})["structuredContent"]
    assert health["total_feedback"] == 2 and health["queued_proposals"] == 1


def test_suggest_fix_names_bad_fields_not_their_values(mcp):
    result = _call(mcp, "suggest_fix", {"skill_name": "rollback", "outcome": "SECRET",
                                        "severity": ["x"], "what_went_wrong": "x"})
    body = json.loads(result["content"][0]["text"])
    assert body["errors"] == ["/outcome", "/severity"] and "SECRET" not in result["content"][0]["text"]


# --- retired names ------------------------------------------------------------


@pytest.mark.parametrize("old, arguments", [
    ("search_skills", {"query": "rollback"}),
    ("list_skills", {}),
    ("list_themes", {}),
    ("get_skill", {"name": "rollback"}),
    ("audit_hub", {}),
    ("fence_value", {"value": "x"}),
    ("check_skill_health", {"skill_name": "rollback"}),
])
def test_retired_names_still_answer_but_are_not_listed(mcp, old, arguments):
    assert old not in _listed(mcp)
    assert _call(mcp, old, arguments)["isError"] is False


def test_a_long_skill_is_cut_at_a_line_with_its_sections(mcp, monkeypatch):
    from nuvel_mcp import server as server_mod

    monkeypatch.setattr(server_mod, "MAX_SKILL_CHARS", 200)
    whole = _call(mcp, "read_skill", {"name": "rollback"})["structuredContent"]
    assert "truncated" not in whole  # the fixture skill is short
    body = "---\nname: rollback\ndescription: Undo a bad deploy\n---\n" + "".join(
        f"## Step {i}\n" + "word " * 30 + "\n" for i in range(10))
    monkeypatch.setattr(mcp.loader, "read_skill", lambda theme, entry: body)
    result = _call(mcp, "read_skill", {"name": "rollback"})
    cut = result["structuredContent"]
    assert cut["truncated"] is True and cut["total_chars"] == len(body)
    assert len(cut["content"]) <= 200 and body.startswith(cut["content"])
    assert cut["content"].endswith("\n")  # at a line
    assert cut["sections"] == [f"Step {i}" for i in range(10)]
    jsonschema.validate(cut, _listed(mcp)["read_skill"]["outputSchema"])
    one = _call(mcp, "read_skill", {"name": "rollback", "section": "Step 9"})["structuredContent"]
    assert "truncated" not in one and one["content"].startswith("## Step 9")


def test_a_retired_name_is_logged_once(mcp, capsys):
    for _ in range(3):
        _call(mcp, "list_themes", {})
    err = capsys.readouterr().err
    assert err.count("Tool list_themes is retired: use find_skills") == 1
