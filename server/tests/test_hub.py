"""Behavioural tests for the native API (repos, commits, links, tags, diff, restore)."""

from __future__ import annotations

SKILL_MD = "---\nname: research\ndescription: Multi-step research with citations.\n---\n# Research\nCite sources."


def make_skill(client, handle="research", content=SKILL_MD):
    r = client.post(
        "/api/v1/repos",
        json={"repo_handle": handle, "repo_type": "skill", "description": "d", "files": {"SKILL.md": {"content": content}}},
    )
    assert r.status_code == 201, r.text
    return r.json()


def make_agent(client, handle="assistant", files=None):
    files = files or {"AGENTS.md": {"content": "You are helpful."}}
    r = client.post("/api/v1/repos", json={"repo_handle": handle, "repo_type": "agent", "files": files})
    assert r.status_code == 201, r.text
    return r.json()


def commit(client, files, parent=None, rebase=False, repo="default/assistant", message="m", headers=None):
    return client.post(
        f"/api/v1/repos/{repo}/commits",
        json={"files": files, "parent_commit": parent, "rebase": rebase, "message": message},
        headers=headers or {},
    )


def head(client, repo="default/assistant"):
    return client.get(f"/api/v1/repos/{repo}").json()["repo"]["head"]["commit_hash"]


# --------------------------------------------------------------------------- repos
def test_create_list_get_patch_delete(client):
    created = make_agent(client)
    assert created["repo"]["full_name"] == "default/assistant"
    assert created["commit"]["files_changed"] == [{"path": "AGENTS.md", "action": "added"}]
    assert created["repo"]["num_commits"] == 1

    dup = client.post("/api/v1/repos", json={"repo_handle": "assistant", "repo_type": "agent"})
    assert dup.status_code == 409

    bad = client.post("/api/v1/repos", json={"repo_handle": "Bad Name", "repo_type": "agent"})
    assert bad.status_code == 422

    make_skill(client)
    agents = client.get("/api/v1/repos", params={"repo_type": "agent"}).json()
    assert [r["handle"] for r in agents["repos"]] == ["assistant"]
    assert client.get("/api/v1/repos", params={"query": "research"}).json()["total"] == 1

    patched = client.patch("/api/v1/repos/default/assistant", json={"description": "new", "tags": ["x"]}).json()
    assert patched["repo"]["description"] == "new" and patched["repo"]["tags"] == ["x"]

    # "-" is the default owner, like LangSmith identifiers without an owner
    assert client.get("/api/v1/repos/-/assistant").status_code == 200
    assert client.delete("/api/v1/repos/default/assistant").status_code == 204
    assert client.get("/api/v1/repos/default/assistant").status_code == 404


# --------------------------------------------------------------------------- commits
def test_commit_patch_semantics_and_noop(client):
    make_agent(client, files={"AGENTS.md": {"content": "v1"}, "notes/a.md": {"content": "a"}, "notes/b.md": {"content": "b"}})
    h1 = head(client)

    r = commit(client, {"AGENTS.md": {"content": "v2"}, "notes/a.md": None}, parent=h1[:8], message="edit")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"] is True
    assert body["commit"]["parent_commit_hash"] == h1
    assert sorted((c["path"], c["action"]) for c in body["commit"]["files_changed"]) == [
        ("AGENTS.md", "modified"),
        ("notes/a.md", "removed"),
    ]
    files = client.get("/api/v1/repos/default/assistant/directories").json()["files"]
    assert set(files) == {"AGENTS.md", "notes/b.md"}
    assert files["AGENTS.md"] == {"type": "file", "content": "v2"}

    # Same content again → no new commit
    again = commit(client, {"AGENTS.md": {"content": "v2"}})
    assert again.status_code == 200 and again.json()["created"] is False

    # Deleting a folder removes everything under it
    commit(client, {"notes": None})
    assert set(client.get("/api/v1/repos/default/assistant/directories").json()["files"]) == {"AGENTS.md"}

    # Old versions stay readable by hash prefix
    old = client.get("/api/v1/repos/default/assistant/directories", params={"version": h1[:10]}).json()
    assert old["files"]["AGENTS.md"]["content"] == "v1"
    assert client.get(f"/api/v1/repos/default/assistant/files/notes/a.md?version={h1[:8]}").json()["content"] == "a"

    commits = client.get("/api/v1/repos/default/assistant/commits").json()
    assert commits["total"] == 3
    assert [c["seq"] for c in commits["commits"]] == [3, 2, 1]


def test_commit_author_from_actor_header(client):
    make_agent(client)
    r = commit(client, {"x.md": {"content": "1"}}, headers={"X-Ctxhub-Actor": "agent:assistant"})
    assert r.json()["commit"]["created_by"] == "agent:assistant"


def test_optimistic_concurrency_and_path_rebase(client):
    """A human edits AGENTS.md while the agent writes memory from the same parent."""
    make_agent(client)
    base = head(client)

    human = commit(client, {"AGENTS.md": {"content": "Be terse."}}, parent=base)
    assert human.status_code == 201

    # Stale parent without rebase → 409 with the current head
    stale = commit(client, {"memories/prefs.md": {"content": "likes tea"}}, parent=base)
    assert stale.status_code == 409
    assert stale.json()["head_commit_hash"] == human.json()["commit"]["commit_hash"]

    # Stale parent with rebase, disjoint path → applied on top of HEAD
    agent = commit(client, {"memories/prefs.md": {"content": "likes tea"}}, parent=base, rebase=True)
    assert agent.status_code == 201, agent.text
    assert agent.json()["rebased"] is True
    files = client.get("/api/v1/repos/default/assistant/directories").json()["files"]
    assert files["AGENTS.md"]["content"] == "Be terse."
    assert files["memories/prefs.md"]["content"] == "likes tea"

    # Stale parent with rebase but the same path changed → 409 listing the path
    clash = commit(client, {"AGENTS.md": {"content": "Be verbose."}}, parent=base, rebase=True)
    assert clash.status_code == 409
    assert clash.json()["conflicting_paths"] == ["AGENTS.md"]

    unknown = commit(client, {"a.md": {"content": "x"}}, parent="deadbeefdeadbeef")
    assert unknown.status_code == 409


def test_path_validation(client):
    make_agent(client)
    for bad in ["../etc/passwd", "a//b", "a/./b", ""]:
        r = commit(client, {bad: {"content": "x"}})
        assert r.status_code == 422, bad
    # leading slash is normalised (deep-agent "/memories/..." style)
    r = commit(client, {"/memories/x.md": {"content": "x"}})
    assert r.status_code == 201
    assert "memories/x.md" in client.get("/api/v1/repos/default/assistant/directories").json()["files"]
    # a file can't live under another file
    r = commit(client, {"AGENTS.md/child.md": {"content": "x"}})
    assert r.status_code == 422


def test_file_size_limit(client, hub_settings):
    make_agent(client)
    r = commit(client, {"big.md": {"content": "x" * (hub_settings.max_file_bytes + 1)}})
    assert r.status_code == 422


# --------------------------------------------------------------------------- links
def test_links_follow_latest_unless_pinned(client):
    skill = make_skill(client)
    v1 = skill["commit"]["commit_hash"]
    make_agent(
        client,
        files={
            "AGENTS.md": {"content": "agent"},
            "skills/research": {"type": "skill", "repo_handle": "research"},
            "skills/pinned": {"type": "skill", "repo_handle": "research", "commit_hash": v1[:8]},
        },
    )
    # Update the skill: unpinned link follows, pinned link stays.
    v2 = commit(client, {"SKILL.md": {"content": SKILL_MD + "\nv2"}}, repo="default/research").json()["commit"]["commit_hash"]

    files = client.get("/api/v1/repos/default/assistant/directories").json()["files"]
    assert files["skills/research"]["commit_hash"] == v2 and files["skills/research"]["pinned"] is False
    assert files["skills/pinned"]["commit_hash"] == v1 and files["skills/pinned"]["pinned"] is True

    flat = client.get("/api/v1/repos/default/assistant/directories", params={"flatten": True}).json()
    assert flat["files"]["skills/research/SKILL.md"].endswith("v2")
    assert not flat["files"]["skills/pinned/SKILL.md"].endswith("v2")

    # prefix filter works through link mounts
    only = client.get(
        "/api/v1/repos/default/assistant/directories", params={"flatten": True, "prefix": "skills/research"}
    ).json()
    assert set(only["files"]) == {"skills/research/SKILL.md"}

    deps = client.get("/api/v1/repos/default/research/dependents").json()["dependents"]
    assert {d["path"] for d in deps} == {"skills/research", "skills/pinned"}


def test_link_validation_and_cycles(client):
    make_skill(client)
    make_agent(client)
    # wrong type
    assert commit(client, {"agents/x": {"type": "agent", "repo_handle": "research"}}).status_code == 422
    # missing target
    assert commit(client, {"skills/x": {"type": "skill", "repo_handle": "nope"}}).status_code == 422
    # self link
    assert commit(client, {"agents/me": {"type": "agent", "repo_handle": "assistant"}}).status_code == 422
    # file nested under a link mount
    assert commit(
        client,
        {"skills/research": {"type": "skill", "repo_handle": "research"}, "skills/research/extra.md": {"content": "x"}},
    ).status_code == 422

    # A ↔ B cycle is stored but not expanded endlessly
    make_agent(client, handle="other", files={"AGENTS.md": {"content": "o"}, "agents/a": {"type": "agent", "repo_handle": "assistant"}})
    assert commit(client, {"agents/other": {"type": "agent", "repo_handle": "other"}}).status_code == 201
    flat = client.get("/api/v1/repos/default/assistant/directories", params={"flatten": True}).json()
    assert flat["files"]["agents/other/AGENTS.md"] == "o"
    assert "cycle" in flat["links"]["agents/other/agents/a"]["error"]

    # Deleting a linked repo leaves a readable, flagged link
    client.delete("/api/v1/repos/default/other")
    files = client.get("/api/v1/repos/default/assistant/directories").json()["files"]
    assert "not found" in files["agents/other"]["error"]


# --------------------------------------------------------------------------- tags
def test_tags_promotion_and_history(client):
    make_agent(client)
    h1 = head(client)
    h2 = commit(client, {"AGENTS.md": {"content": "v2"}}).json()["commit"]["commit_hash"]

    r = client.put("/api/v1/repos/default/assistant/tags/production", json={"commit": h1[:8]})
    assert r.status_code == 200 and r.json()["tag"]["is_environment"] is True
    client.put("/api/v1/repos/default/assistant/tags/v1-release", json={"commit": h1})

    prod = client.get("/api/v1/repos/default/assistant/directories", params={"version": "production"}).json()
    assert prod["commit_hash"] == h1 and prod["files"]["AGENTS.md"]["content"] == "You are helpful."

    client.put("/api/v1/repos/default/assistant/tags/production", json={})  # promote latest
    assert client.get("/api/v1/repos/default/assistant/directories", params={"version": "production"}).json()["commit_hash"] == h2

    repo = client.get("/api/v1/repos/default/assistant").json()["repo"]
    refs = {r["name"]: r for r in repo["refs"]}
    assert refs["production"]["commit_hash"] == h2 and refs["production"]["is_environment"]
    assert refs["v1-release"]["is_environment"] is False

    commits = client.get("/api/v1/repos/default/assistant/commits").json()["commits"]
    assert commits[0]["tags"] == ["production"] and commits[1]["tags"] == ["v1-release"]

    events = client.get("/api/v1/repos/default/assistant/tag-events").json()["events"]
    assert [(e["name"], e["from_commit_hash"], e["to_commit_hash"]) for e in events][:2] == [
        ("production", h1, h2),
        ("v1-release", None, h1),
    ]

    assert client.put("/api/v1/repos/default/assistant/tags/latest", json={}).status_code == 422
    assert client.put("/api/v1/repos/default/assistant/tags/Bad Tag", json={}).status_code == 422
    assert client.delete("/api/v1/repos/default/assistant/tags/v1-release").status_code == 204
    assert client.get("/api/v1/repos/default/assistant/directories", params={"version": "nope"}).status_code == 404


# --------------------------------------------------------------------------- diff & restore
def test_diff_between_commits(client):
    make_agent(client, files={"AGENTS.md": {"content": "line1\nline2"}, "a.md": {"content": "a"}})
    h1 = head(client)
    commit(client, {"AGENTS.md": {"content": "line1\nline2 changed"}, "a.md": None, "b.md": {"content": "b"}})

    d = client.get("/api/v1/repos/default/assistant/diff").json()  # latest vs parent
    assert d["from"]["commit_hash"] == h1
    by_path = {c["path"]: c for c in d["changes"]}
    assert by_path["AGENTS.md"]["action"] == "modified"
    assert by_path["AGENTS.md"]["old"]["content"] == "line1\nline2"
    assert by_path["AGENTS.md"]["new"]["content"] == "line1\nline2 changed"
    assert by_path["a.md"]["action"] == "removed" and by_path["b.md"]["action"] == "added"

    first = client.get("/api/v1/repos/default/assistant/diff", params={"to": h1}).json()
    assert first["from"] is None and {c["action"] for c in first["changes"]} == {"added"}


def test_restore_keeps_memories_by_default(client):
    make_agent(client, files={"AGENTS.md": {"content": "good"}})
    good = head(client)
    commit(client, {"AGENTS.md": {"content": "bad"}, "tools.json": {"content": "{}"}})
    commit(client, {"memories/user.md": {"content": "learned"}}, headers={"X-Ctxhub-Actor": "agent:assistant"})

    r = client.post("/api/v1/repos/default/assistant/restore", json={"commit": good[:8]})
    assert r.status_code == 201, r.text
    assert r.json()["kept_prefixes"] == ["memories"]
    files = client.get("/api/v1/repos/default/assistant/directories").json()["files"]
    assert files["AGENTS.md"]["content"] == "good"
    assert "tools.json" not in files
    assert files["memories/user.md"]["content"] == "learned"
    assert r.json()["commit"]["message"].startswith("Restore ")

    # full restore drops memories too
    client.post("/api/v1/repos/default/assistant/restore", json={"commit": good, "keep_prefixes": []})
    assert set(client.get("/api/v1/repos/default/assistant/directories").json()["files"]) == {"AGENTS.md"}


# --------------------------------------------------------------------------- search & auth
def test_search_content(client):
    make_skill(client)
    make_agent(client, files={"AGENTS.md": {"content": "Always cite SOURCES.\nBe kind."}})
    results = client.get("/api/v1/search", params={"q": "cite sources"}).json()["results"]
    by_repo = {(r["handle"], r["path"]): r for r in results}
    assert set(by_repo) == {("assistant", "AGENTS.md"), ("research", "SKILL.md")}
    assert by_repo[("assistant", "AGENTS.md")]["matches"] == [{"line": 1, "text": "Always cite SOURCES."}]
    assert client.get("/api/v1/search", params={"q": "be kind"}).json()["results"][0]["handle"] == "assistant"
    # LIKE wildcards are escaped
    assert client.get("/api/v1/search", params={"q": "%%"}).json()["results"] == []


def test_auth_required_when_keys_configured(hub_settings, clean_db):
    from ctxhub_server.config import Settings
    from ctxhub_server.main import create_app
    from fastapi.testclient import TestClient

    settings = Settings(database_url=hub_settings.database_url, api_keys="ci:secret-1,agent:secret-2")
    with TestClient(create_app(settings, start_worker=False)) as c:
        assert c.get("/api/v1/repos").status_code == 401
        assert c.get("/api/v1/repos", headers={"X-API-Key": "wrong"}).status_code == 401
        assert c.get("/api/v1/repos", headers={"Authorization": "Bearer secret-1"}).status_code == 200
        r = c.post(
            "/api/v1/repos",
            headers={"X-API-Key": "secret-2"},
            json={"repo_handle": "a", "repo_type": "agent", "files": {"AGENTS.md": {"content": "x"}}},
        )
        assert r.json()["commit"]["created_by"] == "agent"
        assert c.get("/healthz").status_code == 200  # health stays open
