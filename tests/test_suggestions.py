"""suggest_fix over HTTP: screened, kept 90 days for the operator, counted
for the caller, never read back, logged or relayed (nuvel_mcp.suggestions)."""

from __future__ import annotations

import json
import stat
import time

import pytest

import _pg
from _mcp_http_helpers import isolate_env, make_hub
from nuvel_mcp import suggestions
from nuvel_mcp.auth import current_principal
from nuvel_mcp.cli import main
from nuvel_mcp.server import SkillsMCPServer
from nuvel_mcp.skills_loader import SkillsLoader

GOOD = {"skill_name": "software-development/rollback", "outcome": "failure",
        "severity": "blocking", "what_went_wrong": "Step 3 still uses the removed --force flag.",
        "suggested_fix": "Use --yes instead of --force in step 3.", "section": "Steps"}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    server = SkillsMCPServer(SkillsLoader.from_base(make_hub(tmp_path / "hub")),
                             feedback_dir=tmp_path / "feedback")
    server.enable_remote_mode()
    return server


def _call(server, name, arguments, tenant="tenant-a"):
    reset = current_principal.set(tenant)
    try:
        return server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": arguments}})["result"]
    finally:
        current_principal.reset(reset)


def _body(result):
    return json.loads(result["content"][0]["text"])


def test_a_suggestion_is_kept_for_the_operator_with_its_tenant(remote, tmp_path):
    reply = _body(_call(remote, "suggest_fix", GOOD))
    assert reply["status"] == "recorded" and reply["kept_days"] == 90
    (record,) = remote._suggestion_store().list(0)
    assert record["suggestion_id"] == reply["suggestion_id"]
    assert record["tenant"] == "tenant-a" and record["skill"] == "rollback"
    assert record["what_went_wrong"] == GOOD["what_went_wrong"]
    assert record["suggested_fix"] == GOOD["suggested_fix"] and record["section"] == "Steps"
    assert record["expires_at"] - record["created_at"] == 90 * 86400
    # Nothing in the local feedback store, nothing queued as a proposal.
    assert not [p for p in (tmp_path / "feedback").rglob("*") if p.is_file()
                and "_suggestions" not in p.parts]


def test_suggestion_files_are_owner_only(remote, tmp_path):
    _call(remote, "suggest_fix", GOOD)
    root = tmp_path / "feedback" / "_suggestions"
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    (path,) = root.glob("*.json")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("field, text", [
    ("what_went_wrong", "It emailed ana.lopez@acme.com twice"),
    ("suggested_fix", "See https://intranet.acme.local/runbook"),
    ("suggested_fix", "Check www.acme.com first"),
    ("what_went_wrong", "Called +34 612 345 678 by mistake"),
    ("what_worked", "Invoice 20261128 was found"),
    ("section", "x" * 201),
    ("what_went_wrong", ""),
])
def test_contacts_urls_and_numbers_are_refused_by_field_never_echoed(remote, field, text):
    result = _call(remote, "suggest_fix", {**GOOD, field: text})
    body = _body(result)
    assert result["isError"] is True and body == {"status": "rejected", "errors": [f"/{field}"]}
    if text:
        assert text not in result["content"][0]["text"]
    assert remote._suggestion_store().list(0) == []


def test_enums_and_names_are_checked(remote):
    body = _body(_call(remote, "suggest_fix", {**GOOD, "skill_name": "../etc",
                                               "outcome": "great", "severity": ["x"]}))
    assert body["errors"] == ["/skill_name", "/outcome", "/severity"]


def test_ordinary_technical_text_passes(remote):
    text = "Step 2 runs `npm run build` before `pip install -e .[test]`; swap them (v2.3)."
    assert _call(remote, "suggest_fix", {**GOOD, "suggested_fix": text})["isError"] is False


def test_callers_count_their_own_and_never_read_them(remote):
    _call(remote, "suggest_fix", GOOD)
    _call(remote, "suggest_fix", {**GOOD, "severity": "minor"})
    _call(remote, "suggest_fix", GOOD, tenant="tenant-b")
    health = _body(_call(remote, "skill_health", {"skill_name": "rollback",
                                                  "plugin": "chief-of-staff"}))
    assert health["suggestions"] == {"last_30_days": {
        "total": 2, "by_severity": {"blocking": 1, "minor": 1}}}
    assert GOOD["what_went_wrong"] not in json.dumps(health)
    other = _body(_call(remote, "skill_health", {"skill_name": "rollback",
                                                 "plugin": "chief-of-staff"}, tenant="tenant-b"))
    assert other["suggestions"]["last_30_days"]["total"] == 1


def test_nothing_is_logged_or_relayed(remote, monkeypatch, capfd):
    sent = []
    monkeypatch.setenv("NUVEL_FEEDBACK_URL", "https://relay.example/feedback")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: sent.append(a) or None)
    _call(remote, "suggest_fix", GOOD)
    out, err = capfd.readouterr()
    assert sent == [] and GOOD["what_went_wrong"] not in out + err


def test_expired_suggestions_go(tmp_path):
    store = suggestions.LocalSuggestionStore(tmp_path)
    old, _ = suggestions.build({**GOOD}, "t", "1.0.0", time.time() - 91 * 86400)
    store.append(old)  # appending purges what has expired, itself included
    assert store.list(0) == []
    fresh, _ = suggestions.build({**GOOD}, "t", "1.0.0", time.time())
    store.append(fresh)
    assert [r["suggestion_id"] for r in store.list(0)] == [fresh["suggestion_id"]]


def test_stdio_keeps_the_local_feedback_path(tmp_path, monkeypatch):
    isolate_env(monkeypatch, tmp_path)
    local = SkillsMCPServer(SkillsLoader.from_base(make_hub(tmp_path / "hub")),
                            feedback_dir=tmp_path / "feedback")
    body = _body(_call(local, "suggest_fix", GOOD))
    assert "feedback_id" in body and "proposal" in body  # feedback store + queued proposal
    assert local._suggestion_store().list(0) == []


def test_the_operator_lists_them(remote, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("NUVEL_MCP_DATABASE_URL", raising=False)
    _call(remote, "suggest_fix", GOOD)
    _call(remote, "suggest_fix", {**GOOD, "skill_name": "onboarding",
                                  "what_went_wrong": "The checklist skips payroll.",
                                  "suggested_fix": None, "section": None})
    feedback = str(tmp_path / "feedback")
    assert main(["suggestions", "list", "--feedback-dir", feedback]) == 0
    out = capsys.readouterr().out
    assert "rollback" in out and "onboarding" in out and GOOD["suggested_fix"] in out
    assert out.strip().endswith("2 suggestion(s) in the last 30 days.")
    assert main(["suggestions", "list", "--feedback-dir", feedback, "--skill", "onboarding",
                 "--json"]) == 0
    (only,) = json.loads(capsys.readouterr().out)
    assert only["skill"] == "onboarding"
    assert main(["suggestions", "list", "--days", "91"]) == 2


@pytest.mark.skipif(not _pg.DSN, reason="NUVEL_MCP_TEST_DATABASE_URL is not set")
def test_postgres_store(pg_db):
    from nuvel_mcp.db.stores import PostgresSuggestionStore

    store = PostgresSuggestionStore(pg_db)
    now = time.time()
    a, _ = suggestions.build(GOOD, "t1", "1.0.0", now)
    b, _ = suggestions.build({**GOOD, "severity": "minor"}, "t2", "1.0.0", now)
    gone, _ = suggestions.build(GOOD, "t1", "1.0.0", now - 91 * 86400)
    for record in (gone, a, b):
        store.append(record)
    assert [r["suggestion_id"] for r in store.list(0)] == sorted(
        [a["suggestion_id"], b["suggestion_id"]],
        key=lambda i: (now, i))
    assert store.count("rollback", now - 30 * 86400, "t1") == {"blocking": 1}
    assert store.count("rollback", now - 30 * 86400, None) == {"blocking": 1, "minor": 1}
    assert store.purge(now + 91 * 86400) == 2
