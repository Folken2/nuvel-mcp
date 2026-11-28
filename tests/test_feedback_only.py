"""Hub-optional server, --tools allow-list and ToolInputError conversion."""

import json

import pytest

from nuvel_mcp.cli import main
from nuvel_mcp.server import (
    FEEDBACK_TOOLS,
    HTTP_DEFAULT_TOOLS,
    HUB_TOOLS,
    McpError,
    SkillsMCPServer,
    ToolInputError,
)


def test_no_hub_lists_only_feedback_tools(tmp_path):
    s = SkillsMCPServer(None, feedback_dir=tmp_path)
    names = {t["name"] for t in s.handle_tools_list({})["tools"]}
    assert names == FEEDBACK_TOOLS == {"record", "skill_health", "suggest_fix"}
    assert s.handle_resources_list({})["resources"] == []


def test_constants():
    assert FEEDBACK_TOOLS == {"record", "skill_health", "suggest_fix"}
    assert HUB_TOOLS == {"find_skills", "read_skill", "browse_skills", "install_skill"}
    assert not (HUB_TOOLS & FEEDBACK_TOOLS)
    assert HTTP_DEFAULT_TOOLS == {"find_skills", "read_skill", "browse_skills", "record",
                                  "skill_health"}


def test_tools_allowlist_filters_list_and_call(tmp_path):
    s = SkillsMCPServer(None, feedback_dir=tmp_path, tools=frozenset({"skill_health"}))
    assert [t["name"] for t in s.handle_tools_list({})["tools"]] == ["skill_health"]
    for name in ("suggest_fix", "record_feedback"):  # retired names follow their successor
        with pytest.raises(McpError):
            s.handle_tools_call({"name": name, "arguments": {}})


def test_hub_tool_unavailable_without_loader(tmp_path):
    s = SkillsMCPServer(None, feedback_dir=tmp_path)
    with pytest.raises(McpError):
        s.handle_tools_call({"name": "search_skills", "arguments": {"query": "x"}})


def test_explicit_skills_dir_without_index_still_errors(tmp_path, capsys):
    assert main(["serve", "--skills-dir", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "index.json" in err or str(tmp_path) in err, err


def test_tools_allowlist_with_a_real_hub_loader(tmp_path):
    from _mcp_http_helpers import make_hub
    from nuvel_mcp.skills_loader import SkillsLoader

    loader = SkillsLoader(make_hub(tmp_path))
    s = SkillsMCPServer(loader, feedback_dir=tmp_path / "fb",
                        tools=frozenset({"find_skills", "check_skill_health"}))
    # A retired name in the allow-list stands for its successor.
    assert {t["name"] for t in s.handle_tools_list({})["tools"]} == {"find_skills", "skill_health"}
    result = s.handle_tools_call({"name": "find_skills", "arguments": {"query": "rollback"}})
    assert not result.get("isError")
    assert not s.handle_tools_call({"name": "list_skills", "arguments": {}}).get("isError")
    with pytest.raises(McpError):
        s.handle_tools_call({"name": "get_skill", "arguments": {"name": "rollback"}})


def test_tools_flag_parsed_to_frozenset():
    import argparse

    from nuvel_mcp.cli import add_serve_arguments

    p = argparse.ArgumentParser()
    add_serve_arguments(p)
    args = p.parse_args(["--tools", "record_feedback, check_skill_health"])
    assert args.tools == frozenset({"record_feedback", "check_skill_health"})
    assert args.skills_dir is None


def test_tool_input_error_becomes_rejected_result(tmp_path):
    s = SkillsMCPServer(None, feedback_dir=tmp_path)

    def boom(args):
        raise ToolInputError(["a is required", "b is bad"])

    s._tools["record_feedback"] = boom
    result = s.handle_tools_call({"name": "record_feedback", "arguments": {}})
    assert result["isError"] is True
    assert json.loads(result["content"][0]["text"]) == {
        "status": "rejected",
        "errors": ["a is required", "b is bad"],
    }
