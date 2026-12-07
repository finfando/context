"""The official ``langsmith`` SDK's Context Hub methods, pointed at ctxhub."""

from __future__ import annotations

import pytest

langsmith = pytest.importorskip("langsmith")
from langsmith.schemas import FileEntry, SkillEntry  # noqa: E402


@pytest.fixture()
def ls_client(live_hub, clean_db, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    return langsmith.Client(api_url=f"{live_hub}/langsmith", api_key="unused-in-dev-mode")


def test_push_pull_list_delete_roundtrip(ls_client):
    url = ls_client.push_skill(
        "deep-research",
        files={"SKILL.md": FileEntry(content="---\nname: deep-research\ndescription: d\n---\nResearch.")},
        description="Multi-step research",
        tags=["research"],
    )
    assert "/context/deep-research/" in url
    assert ls_client.skill_exists("deep-research")

    ls_client.push_agent(
        "email-assistant",
        files={
            "AGENTS.md": FileEntry(content="You are an email triage assistant."),
            "tools.json": FileEntry(content='{"tools": []}'),
            "skills/research": SkillEntry(repo_handle="deep-research"),
        },
        description="Triage email",
    )
    agent = ls_client.pull_agent("email-assistant")
    assert agent.files["AGENTS.md"].content == "You are an email triage assistant."
    link = agent.files["skills/research"]
    assert link.type == "skill" and link.repo_handle == "deep-research" and link.commit_hash

    first_hash = agent.commit_hash
    # Second push with optimistic concurrency + delete a path
    ls_client.push_agent(
        "email-assistant",
        files={"AGENTS.md": FileEntry(content="v2"), "tools.json": None},
        parent_commit=first_hash[:8],
    )
    latest = ls_client.pull_agent("email-assistant")
    assert latest.files["AGENTS.md"].content == "v2" and "tools.json" not in latest.files

    # Pin by hash, both as argument and inline in the identifier
    assert ls_client.pull_agent("email-assistant", version=first_hash[:8]).commit_hash == first_hash
    assert ls_client.pull_agent(f"default/email-assistant:{first_hash[:8]}").commit_hash == first_hash

    # Stale parent → 409 conflict surfaces as a LangSmith error
    with pytest.raises(Exception) as exc:
        ls_client.push_agent("email-assistant", files={"AGENTS.md": FileEntry(content="v3")}, parent_commit=first_hash[:8])
    assert "409" in str(exc.value) or "onflict" in type(exc.value).__name__

    agents = ls_client.list_agents(query="email")
    assert [r.repo_handle for r in agents.repos] == ["email-assistant"]
    assert agents.repos[0].num_commits == 2
    assert [r.repo_handle for r in ls_client.list_skills().repos] == ["deep-research"]

    ls_client.delete_agent("email-assistant")
    assert not ls_client.agent_exists("email-assistant")


def test_pull_by_environment_tag(ls_client, live_hub):
    import httpx

    ls_client.push_agent("a", files={"AGENTS.md": FileEntry(content="prod version")})
    ls_client.push_agent("a", files={"AGENTS.md": FileEntry(content="dev version")})
    first = httpx.get(f"{live_hub}/api/v1/repos/default/a/commits").json()["commits"][-1]["commit_hash"]
    httpx.put(f"{live_hub}/api/v1/repos/default/a/tags/production", json={"commit": first})
    assert ls_client.pull_agent("a:production").files["AGENTS.md"].content == "prod version"
    assert ls_client.pull_agent("a").files["AGENTS.md"].content == "dev version"
