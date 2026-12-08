"""Deep agent runtime tests: the real deepagents graph, hub-backed files, Postgres checkpoints.

The offline scripted model plays the model's part, so every hub commit, tool call,
subagent run and checkpoint here is real.
"""

from __future__ import annotations

import json
import uuid

import pytest
from ctxhub import AgentEntry, Client, FileEntry, SkillEntry
from ctxhub_deepagent.app import create_app
from ctxhub_deepagent.backends import HubMemoryBackend, HubSnapshotBackend, skills_view
from ctxhub_deepagent.checkpoints import Checkpoints
from ctxhub_deepagent.config import Settings
from ctxhub_deepagent.models import ClaudeProvider, ScriptedProvider
from ctxhub_deepagent.runtime import DeepAgentRunner, Turn, describe_error
from ctxhub_deepagent.scripted import SCRATCH_NOTES, ScriptedChatModel
from ctxhub_playground.context import resolve_context
from ctxhub_playground.seed import seed
from ctxhub_playground.store import ThreadStore
from fastapi.testclient import TestClient

from conftest import TEST_DB

AGENT = "default/assistant"
PREFS = "memories/user/preferences.md"


@pytest.fixture()
def hub(client):
    h = Client(http_client=client)
    seed(h, AGENT)
    return h


@pytest.fixture()
def store():
    s = ThreadStore(TEST_DB, schema="deepagent")
    s.open()
    yield s
    s.close()


@pytest.fixture()
def checkpoints(store):
    c = Checkpoints(TEST_DB)
    c.open()
    yield c
    c.close()


def make_runner(hub, store, checkpoints, provider=None, **settings):
    cfg = Settings(database_url=TEST_DB, llm="scripted", scripted_delay=0, **settings)
    return DeepAgentRunner(hub, store, checkpoints, provider or ScriptedProvider(delay=0), cfg)


@pytest.fixture()
def runner(hub, store, checkpoints):
    return make_runner(hub, store, checkpoints)


def run(runner, store, text, *, thread=None, version="latest"):
    thread = thread or store.create(AGENT, version)
    events = list(runner.run_turn(thread["id"], text, version))
    assert events[-1]["type"] == "done", events
    assert not of_type(events, "error"), of_type(events, "error")
    return thread, events


def of_type(events, t):
    return [e for e in events if e["type"] == t]


def thread_state(runner, thread):
    """The thread's LangGraph state, read back from its Postgres checkpoint through the graph."""
    agent, _ = runner.build(runner._resolve(AGENT, "latest"))
    return agent.get_state({"configurable": {"thread_id": str(thread["id"])}}).values


# --------------------------------------------------------------------------- backends
def test_backends_map_the_hub_repo(hub):
    ctx = resolve_context(hub, AGENT, "production")
    skills = HubSnapshotBackend(skills_view(ctx), mount="/skills/", version="production")
    assert {e["path"] for e in skills.ls("/").entries} == {"/email-writer/", "/research-notes/"}
    assert [e["path"] for e in skills.ls("/research-notes").entries] == ["/research-notes/SKILL.md", "/research-notes/templates/"]
    assert "Restate the question" in skills.read("/research-notes/SKILL.md").file_data["content"]
    assert [m["path"] for m in skills.glob("*.md").matches] == [
        "/email-writer/SKILL.md", "/research-notes/SKILL.md", "/research-notes/templates/notes.md"]
    assert skills.grep("Subject line").matches[0]["path"] == "/email-writer/SKILL.md"
    denied = skills.write("/research-notes/SKILL.md", "hacked")
    assert "read-only" in denied.error and "production" in denied.error
    assert skills.read("/nope.md").error

    records = []
    memory = HubMemoryBackend(hub.with_actor("agent:assistant"), ctx, on_commit=records.append)
    assert memory.write("/user/preferences.md", "- Likes tea\n").error is None
    edited = memory.edit("/user/preferences.md", "tea", "green tea")
    assert edited.error is None and edited.occurrences == 1
    assert memory.edit("/user/preferences.md", "coffee", "x").error  # old_string not found
    assert memory.write("/../AGENTS.md", "x").error  # path escapes are refused
    assert hub.read_file(AGENT, PREFS) == "- Likes green tea\n"
    assert [c.message for c in hub.list_commits(AGENT, limit=2)] == [f"memory: edit {PREFS}", f"memory: write {PREFS}"]
    assert hub.list_commits(AGENT, limit=1)[0].created_by == "agent:assistant"
    assert [r.path for r in records] == ["/memories/user/preferences.md"] * 2
    assert memory.delete("/user").error is None  # directories delete recursively, in one commit
    assert PREFS not in hub.pull_agent(AGENT).files and ctx.memories == {}

    read_only = HubMemoryBackend(hub, ctx, writable=False)
    assert "read-only" in read_only.write("/x.md", "y").error


def test_concurrent_edit_of_the_same_memory_file_is_rebased(hub):
    """Someone else appends to the file after the turn read it: the edit is re-applied on top."""
    hub.with_actor("agent:assistant").write_file(AGENT, PREFS, "- Likes tea\n")
    ctx = resolve_context(hub, AGENT, "latest")
    hub.write_file(AGENT, PREFS, "- Likes tea\n- Works at ACME\n")  # a person, in the web UI
    memory = HubMemoryBackend(hub.with_actor("agent:assistant"), ctx)
    assert memory.edit("/user/preferences.md", "tea", "jasmine tea").error is None
    assert hub.read_file(AGENT, PREFS) == "- Likes jasmine tea\n- Works at ACME\n"


# --------------------------------------------------------------------------- scripted end to end
def test_remember_commits_memory_and_a_new_thread_recalls_it(hub, runner, store, checkpoints):
    thread, events = run(runner, store, "Remember that I prefer short answers")
    ctx = of_type(events, "context")[0]
    assert ctx["runtime"] == "deepagent" and {"write_todos", "task", "edit_file"} <= set(ctx["tools"])
    assert [m["path"] for m in ctx["filesystem"]][:2] == ["/memories/", "/skills/"]
    assert ctx["subagent_names"] == ["general-purpose"]

    call = of_type(events, "tool_call")[0]
    assert call["name"] == "write_file" and call["input"]["file_path"] == "/" + PREFS
    result = of_type(events, "tool_result")[0]
    assert not result["is_error"] and result["commit_hash"] and result["url"]
    assert of_type(events, "memory")[0]["memories"] == {PREFS: "- Prefers short answers\n"}
    assert "saved that to `memories/user/preferences.md`" in of_type(events, "message")[-1]["text"]
    assert of_type(events, "text_delta")  # the model's text streams

    head = hub.list_commits(AGENT, limit=1)[0]
    assert head.commit_hash == result["commit_hash"] and head.created_by == "agent:assistant"
    assert hub.read_file(AGENT, PREFS) == "- Prefers short answers\n"

    saved = store.get(thread["id"])
    assert saved["title"] == "Remember that I prefer short answers"
    assert [t["role"] for t in saved["transcript"]] == ["user", "tool", "assistant"]
    # LangGraph keeps the model-facing state in a Postgres checkpoint for the thread
    assert [m.type for m in thread_state(runner, thread)["messages"]] == ["human", "ai", "tool", "ai"]

    # Adding a second fact edits the file (a second commit) instead of overwriting it
    _, events = run(runner, store, "My name is Ada", thread=thread)
    assert of_type(events, "tool_call")[0]["name"] == "edit_file"
    assert hub.read_file(AGENT, PREFS) == "- Prefers short answers\n- User's name is Ada\n"

    # A brand-new thread sees the memory: it comes from the hub, not from the thread
    _, events = run(runner, store, "hello")
    assert of_type(events, "message")[0]["text"].startswith("Hi Ada! (Keeping it short")


def test_recall_forget_skill_and_time(hub, runner, store):
    thread, _ = run(runner, store, "My name is Ada")
    _, events = run(runner, store, "What do you remember about me?", thread=thread)
    assert [c["name"] for c in of_type(events, "tool_call")] == ["read_file"]
    assert "User's name is Ada" in of_type(events, "message")[-1]["text"]

    _, events = run(runner, store, "forget Ada", thread=thread)
    assert of_type(events, "tool_call")[0]["name"] == "delete"
    assert of_type(events, "tool_result")[0]["commit_hash"]
    assert PREFS not in hub.pull_agent(AGENT).files

    _, events = run(runner, store, "Use the research notes skill to compare Postgres and MySQL", thread=thread)
    res = of_type(events, "tool_result")[0]
    assert res["name"] == "read_file" and res["path"] == "/skills/research-notes/SKILL.md"
    assert "Restate the question" in res["output"] and res["commit_hash"] is None  # reads are not commits

    _, events = run(runner, store, "what time is it?", thread=thread)
    assert of_type(events, "tool_call")[0]["name"] == "get_current_time"
    assert "UTC" in of_type(events, "message")[-1]["text"]


def test_plan_and_delegate_uses_todos_a_subagent_and_scratch_files(hub, runner, store, checkpoints):
    before = hub.get_repo(AGENT).head.commit_hash
    thread, events = run(runner, store, "Plan a comparison of Postgres and MySQL and delegate the research")
    calls = of_type(events, "tool_call")
    assert [c["name"] for c in calls if not c["subagent"]] == ["write_todos", "task", "write_todos", "write_file"]
    # The subagent works in its own namespace; its tool calls are labelled with its type
    sub = [c for c in calls if c["subagent"]]
    assert [(c["name"], c["subagent"]) for c in sub] == [("ls", "general-purpose")]
    task = next(r for r in of_type(events, "tool_result") if r["name"] == "task")
    assert "research-notes" in task["output"] and "offline scripted subagent" in task["output"]

    todos = of_type(events, "todos")
    assert [t["status"] for t in todos[0]["todos"]] == ["in_progress", "pending", "pending"]
    assert [t["status"] for t in todos[-1]["todos"]] == ["completed", "completed", "completed"]
    assert todos[0]["todos"][0]["content"] == "Research: comparison of Postgres and MySQL"
    assert SCRATCH_NOTES in of_type(events, "message")[-1]["text"]

    # Scratch files and todos live in the thread's checkpoint, not in the hub
    state = thread_state(runner, thread)
    assert SCRATCH_NOTES in state["files"] and len(state["todos"]) == 3
    assert hub.get_repo(AGENT).head.commit_hash == before

    # …and survive into the next turn of the same thread
    _, events = run(runner, store, "what do you remember?", thread=thread)
    assert SCRATCH_NOTES in thread_state(runner, thread)["files"]


def test_production_thread_pins_instructions_but_learns_at_latest(hub, runner, store):
    prod = hub.get_repo(AGENT).ref("production")
    hub.write_file(AGENT, "AGENTS.md", "# Atlas v2\nNew draft.")  # a person edits latest mid-conversation
    hub.write_file("default/research-notes", "SKILL.md", "---\nname: research-notes\ndescription: Draft v2.\n---\nDraft")
    thread = store.create(AGENT, "production")
    _, events = run(runner, store, "remember that I work at ACME", thread=thread, version="production")
    ctx = of_type(events, "context")[0]
    assert ctx["instructions_commit"] == prod and ctx["agents_md"].startswith("# Atlas, personal assistant")
    assert not of_type(events, "tool_result")[0]["is_error"]

    files = hub.pull_agent(AGENT).files
    assert files["AGENTS.md"].content.startswith("# Atlas v2")  # the person's edit is kept
    assert "Works at ACME" in files[PREFS].content
    assert hub.get_repo(AGENT).ref("production") == prod  # memory never moves the promotion


def test_each_turn_rereads_memory_and_skills_from_the_hub(hub, store, checkpoints):
    seen: list[str] = []

    class Recording(ScriptedChatModel):
        def _respond(self, messages, tools):
            seen.append(str(messages[0].text))
            return super()._respond(messages, tools)

    class Provider(ScriptedProvider):
        def for_turn(self, ctx, **flags):
            return Recording(ctx=ctx, delay=0, **flags)

    runner = make_runner(hub, store, checkpoints, provider=Provider(delay=0))
    thread, _ = run(runner, store, "hello")
    assert "Prefers jazz" not in seen[-1] and "**research-notes**" in seen[-1]
    # Between turns: a person edits memory in the web UI, and a new skill is linked on latest
    hub.write_file(AGENT, PREFS, "- Prefers jazz\n")
    hub.push_skill("default/triage", files={"SKILL.md": FileEntry(content="---\nname: triage\ndescription: Sort tickets.\n---\nT")})
    hub.commit(AGENT, {"skills/triage": SkillEntry(repo_handle="triage")})
    run(runner, store, "hello again", thread=thread)
    assert "Prefers jazz" in seen[-1] and "**triage**: Sort tickets." in seen[-1]
    assert "instructions @ `latest`" in seen[-1] and "/memories/user/preferences.md" in seen[-1]


def test_tools_json_controls_memory_writes_and_skills(hub, runner, store):
    hub.write_file(AGENT, "tools.json", json.dumps({"tools": ["memory_list", "memory_read"]}))
    _, events = run(runner, store, "remember that I like jazz")
    ctx = of_type(events, "context")[0]
    assert "read-only" in ctx["filesystem"][0]["access"] and "/skills/" not in [m["path"] for m in ctx["filesystem"]]
    assert "get_current_time" not in ctx["tools"]
    assert not of_type(events, "tool_call") and "disabled" in of_type(events, "message")[0]["text"]
    assert PREFS not in hub.pull_agent(AGENT).files


def test_linked_agent_repo_becomes_a_task_subagent(hub, runner, store):
    hub.push_agent("default/fact-checker", files={"AGENTS.md": FileEntry(content="# Fact checker\nVerify every claim.")})
    hub.commit(AGENT, {"agents/fact-checker": AgentEntry(repo_handle="fact-checker")})
    turn = runner._resolve(AGENT, "latest")
    assert turn.subagents == [{"name": "fact-checker", "description": "Fact checker",
                               "system_prompt": "# Fact checker\nVerify every claim."}]
    _, events = run(runner, store, "hi")
    assert of_type(events, "context")[0]["subagent_names"] == ["general-purpose", "fact-checker"]


# --------------------------------------------------------------------------- failures
class _Exploding(ScriptedChatModel):
    def _respond(self, messages, tools):
        raise RuntimeError("model fell over")


class _ExplodingProvider(ScriptedProvider):
    def for_turn(self, ctx, **flags):
        return _Exploding(ctx=ctx, delay=0, **flags)


def test_a_failed_turn_reports_the_error_and_the_thread_stays_usable(hub, store, checkpoints):
    broken = make_runner(hub, store, checkpoints, provider=_ExplodingProvider(delay=0))
    thread = store.create(AGENT, "latest")
    events = list(broken.run_turn(thread["id"], "hello", "latest"))
    assert "model fell over" in of_type(events, "error")[0]["message"] and events[-1]["type"] == "done"
    assert store.get(thread["id"])["transcript"][-1]["role"] == "error"

    _, events = run(make_runner(hub, store, checkpoints), store, "remember that I like tea", thread=thread)
    assert of_type(events, "tool_result")[0]["commit_hash"]

    looping = make_runner(hub, store, checkpoints, recursion_limit=3)
    events = list(looping.run_turn(thread["id"], "Plan a trip and delegate the research", "latest"))
    assert "recursion limit" in of_type(events, "error")[0]["message"]


def test_describe_error():
    import anthropic
    import httpx2
    from langchain_core.exceptions import ModelRefusalError

    assert describe_error(ModelRefusalError("no")) == "The model declined this request."
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    auth = anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=req), body=None)
    assert "authentication failed" in describe_error(auth)
    assert describe_error(ValueError("x")) == "Unexpected error: ValueError: x"


# --------------------------------------------------------------------------- Claude wiring
def test_claude_provider_configuration(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    from langchain.agents.middleware import ModelFallbackMiddleware
    from langchain_core.messages import HumanMessage

    provider = ClaudeProvider(Settings(database_url=TEST_DB, model="claude-opus-5-5", effort="high", fallback_model="claude-opus-4-8"))
    payload = provider.model._get_request_payload([HumanMessage("hi")])
    assert payload["model"] == "claude-opus-5-5" and payload["thinking"] == {"type": "adaptive"}
    assert payload["output_config"] == {"effort": "high"} and payload["max_tokens"] == 64000
    assert provider.model.streaming
    [fallback] = provider.middleware()
    assert isinstance(fallback, ModelFallbackMiddleware) and fallback.models[0].model == "claude-opus-4-8"
    assert ClaudeProvider(Settings(database_url=TEST_DB, fallback_model="")).middleware() == []


# --------------------------------------------------------------------------- HTTP service
def test_http_api_streams_turns_and_deletes_checkpoints(hub):
    settings = Settings(database_url=TEST_DB, seed=False, llm="scripted", scripted_delay=0)
    app = create_app(settings, hub=hub, provider=ScriptedProvider(delay=0))
    with TestClient(app) as api:
        cfg = api.get("/api/config").json()
        assert cfg["runtime"] == "deepagent" and cfg["llm"] == "scripted" and cfg["framework"].startswith("deepagents 0.7")
        preview = api.get("/api/context", params={"version": "production"}).json()
        assert preview["runtime"] == "deepagent" and preview["skills"][0]["path"].startswith("/skills/")

        thread = api.post("/api/threads", json={"version": "latest"}).json()["thread"]
        with api.stream("POST", f"/api/threads/{thread['id']}/messages", json={"content": "remember that I am a pilot"}) as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            events = [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]
        assert events[0]["type"] == "context" and events[-1]["type"] == "done"
        assert any(e["type"] == "tool_result" and e["commit_hash"] for e in events)

        full = api.get(f"/api/threads/{thread['id']}").json()["thread"]
        assert full["title"] == "remember that I am a pilot" and len(full["transcript"]) == 3
        saver = app.state.checkpoints.saver
        config = {"configurable": {"thread_id": thread["id"]}}
        assert saver.get_tuple(config) is not None
        assert api.delete(f"/api/threads/{thread['id']}").status_code == 204
        assert saver.get_tuple(config) is None
        assert api.get(f"/api/threads/{uuid.uuid4()}").status_code == 404


def test_turn_settings_budget_memory_into_the_prompt(hub):
    hub.with_actor("agent:assistant").commit(AGENT, {
        "memories/a.md": FileEntry(content="a" * 50), "memories/b.md": FileEntry(content="b" * 50)})
    turn = Turn(resolve_context(hub, AGENT, "latest"), memory_inline_bytes=60)
    assert turn.memory_sources == ["/memories/a.md", "/memories/user/preferences.md", "/memories/agent/lessons.md"]
    assert turn.memory_unloaded == ["/memories/b.md"] and "`/memories/b.md`" in turn.system_prompt()
