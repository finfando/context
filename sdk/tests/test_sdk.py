"""SDK + CLI tests against the in-process hub."""

from __future__ import annotations

import json

import pytest
from ctxhub import (
    Client,
    ConflictError,
    FileEntry,
    NotFoundError,
    SkillEntry,
    parse_identifier,
)
from ctxhub.cli import MARKER, main

SKILL = "---\nname: email-writer\ndescription: Draft emails.\n---\nWrite clearly."


@pytest.fixture()
def hub(client):
    return Client(http_client=client)


def test_parse_identifier():
    assert parse_identifier("a") == ("-", "a", None)
    assert parse_identifier("o/a") == ("o", "a", None)
    assert parse_identifier("o/a:production") == ("o", "a", "production")
    assert parse_identifier("a:latest").version is None
    for bad in ["", "/a", "a/", "a/b/c"]:
        with pytest.raises(ValueError):
            parse_identifier(bad)


def test_push_pull_like_langsmith(hub):
    hub.push_skill("email-writer", files={"SKILL.md": FileEntry(content=SKILL)}, description="Emails")
    first = hub.push_agent(
        "assistant",
        files={"AGENTS.md": "You are helpful.", "skills/email": SkillEntry(repo_handle="email-writer")},
        description="Demo",
        tags=["demo"],
        message="init",
    )
    assert first.created and first.commit.message == "init"
    assert hub.agent_exists("assistant") and not hub.skill_exists("assistant")

    agent = hub.pull_agent("assistant")
    assert agent.text("AGENTS.md") == "You are helpful."
    link = agent.files["skills/email"]
    assert link.type == "skill" and link.pinned is False and link.commit_hash

    # Re-pushing a pulled context unchanged is a no-op (unpinned links stay unpinned)
    again = hub.push_agent("assistant", files=dict(agent.files))
    assert again.created is False

    flat = hub.pull("default/assistant")
    assert flat.files["skills/email/SKILL.md"] == SKILL
    assert flat.links["skills/email"].repo_type == "skill"

    with pytest.raises(ConflictError) as exc:
        hub.push_agent("assistant", files={"AGENTS.md": "x"}, parent_commit="0" * 8)
    assert exc.value.head_commit_hash == first.commit_hash

    with pytest.raises(NotFoundError):
        hub.pull_agent("missing")

    repos = hub.list_agents(query="demo")
    assert [r.full_name for r in repos.repos] == ["default/assistant"]
    assert repos.repos[0].tags == ["demo"]


def test_history_tags_diff_restore(hub):
    hub.push_agent("a", files={"AGENTS.md": "v1"})
    v1 = hub.get_repo("a").head.commit_hash
    hub.write_file("a", "AGENTS.md", "v2")
    hub.with_actor("agent:a").write_file("a", "memories/notes.md", "- likes tea\n")

    commits = hub.list_commits("a")
    assert [c.created_by for c in commits][:1] == ["agent:a"]
    assert commits[1].message == "Update AGENTS.md"

    hub.promote("a", "production", v1[:8])
    assert hub.pull_agent("a:production").text("AGENTS.md") == "v1"
    assert hub.read_file("a:production", "AGENTS.md") == "v1"
    assert hub.get_repo("a").ref("production") == v1

    d = hub.diff("a", from_=v1)
    assert {(c.path, c.action) for c in d.changes} == {("AGENTS.md", "modified"), ("memories/notes.md", "added")}

    restored = hub.restore("a", v1)
    assert restored.created
    files = hub.pull_agent("a").files
    assert files["AGENTS.md"].content == "v1" and "memories/notes.md" in files

    commit, entries = hub.get_commit("a", "production")
    assert commit.commit_hash == v1 and [e.path for e in entries] == ["AGENTS.md"]
    hub.delete_file("a", "memories/notes.md")
    assert "memories/notes.md" not in hub.pull_agent("a").files


def test_cli_pull_edit_push_roundtrip(hub, tmp_path, capsys):
    hub.push_skill("email-writer", files={"SKILL.md": SKILL})
    hub.push_agent(
        "assistant",
        files={"AGENTS.md": "v1", "notes/old.md": "old", "skills/email": SkillEntry(repo_handle="email-writer")},
    )
    hub.promote("assistant", "staging")
    work = tmp_path / "assistant"

    assert main(["pull", "assistant:staging", str(work)], client=hub) == 0
    assert (work / "skills/email/SKILL.md").read_text() == SKILL
    marker = json.loads((work / MARKER).read_text())
    assert marker["identifier"] == "default/assistant" and set(marker["files"]) == {"AGENTS.md", "notes/old.md"}

    # Edit, add, delete locally; linked skill files must NOT be pushed
    (work / "AGENTS.md").write_text("v2")
    (work / "tools.json").write_text('{"tools": []}')
    (work / "notes/old.md").unlink()
    (work / "skills/email/SKILL.md").write_text("tampered")
    assert main(["push", str(work), "-m", "edit locally"], client=hub) == 0
    out = capsys.readouterr().out
    assert "M AGENTS.md" in out and "A tools.json" in out and "D notes/old.md" in out

    files = hub.pull_agent("assistant").files
    assert set(files) == {"AGENTS.md", "tools.json", "skills/email"}
    assert hub.pull_skill("email-writer").text("SKILL.md") == SKILL
    assert main(["push", str(work)], client=hub) == 0
    assert "Nothing to push" in capsys.readouterr().out

    # Someone else changes the same file → push conflicts until --rebase (different path) or pull
    hub.write_file("assistant", "AGENTS.md", "remote edit")
    (work / "extra.md").write_text("x")
    assert main(["push", str(work)], client=hub) == 1
    assert "pull first or retry with --rebase" in capsys.readouterr().err
    assert main(["push", str(work), "--rebase"], client=hub) == 0
    assert hub.read_file("assistant", "AGENTS.md") == "remote edit"  # untouched path kept

    # Refuse to clobber an unrelated non-empty directory
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("mine")
    assert main(["pull", "assistant", str(other)], client=hub) == 1
    assert main(["log", "assistant", "-n", "2"], client=hub) == 0
    assert main(["ls"], client=hub) == 0
    assert main(["diff", "assistant"], client=hub) == 0
    assert "+++ b/extra.md" in capsys.readouterr().out


def test_cli_push_new_skill_infers_type(hub, tmp_path):
    d = tmp_path / "skill"
    d.mkdir()
    (d / "SKILL.md").write_text(SKILL)
    (d / "templates").mkdir()
    (d / "templates/reply.md").write_text("Hi {name}")
    assert main(["push", str(d), "email-writer", "-m", "first"], client=hub) == 0
    repo = hub.get_repo("email-writer")
    assert repo.repo_type == "skill" and repo.num_commits == 1
    assert set(hub.pull_skill("email-writer").files) == {"SKILL.md", "templates/reply.md"}
