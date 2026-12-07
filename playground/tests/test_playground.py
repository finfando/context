"""Playground agent tests: scripted model end to end, context resolution, Claude adapter."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaMessage
from ctxhub import Client
from ctxhub_playground.agent import Agent, consistent_history
from ctxhub_playground.app import create_app
from ctxhub_playground.config import Settings
from ctxhub_playground.context import parse_frontmatter, resolve_context
from ctxhub_playground.llm.claude import ClaudeModel, echo_safe_content
from ctxhub_playground.llm.scripted import ScriptedModel
from ctxhub_playground.seed import seed
from ctxhub_playground.store import ThreadStore
from ctxhub_playground.tools import enabled_tools, memory_path
from fastapi.testclient import TestClient

from conftest import TEST_DB

AGENT = "default/assistant"


@pytest.fixture()
def hub(client):
    return Client(http_client=client)


@pytest.fixture()
def store():
    s = ThreadStore(TEST_DB)
    s.open()
    yield s
    s.close()


@pytest.fixture()
def agent(hub, store):
    seed(hub, AGENT)
    return Agent(hub, store, ScriptedModel(delay=0))


def run(agent: Agent, store: ThreadStore, text: str, *, thread=None, version="latest"):
    thread = thread or store.create(AGENT, version)
    events = list(agent.run_turn(thread["id"], text, version))
    assert events[-1]["type"] == "done", events
    return thread, events


def of_type(events, t):
    return [e for e in events if e["type"] == t]


# --------------------------------------------------------------------------- unit
def test_helpers():
    assert parse_frontmatter("---\nname: x\ndescription: y\n---\nbody") == ({"name": "x", "description": "y"}, "body")
    assert parse_frontmatter("no frontmatter") == ({}, "no frontmatter")
    assert memory_path("prefs.md") == "memories/prefs.md"
    assert memory_path("/memories/user/a.md") == "memories/user/a.md"
    for bad in ["memories", "", "memories/../AGENTS.md", "../x"]:
        with pytest.raises(ValueError):
            memory_path(bad)
    assert enabled_tools(None)[0] == "memory_list"
    assert enabled_tools({"tools": [{"name": "load_skill"}, {"name": "memory_list", "enabled": False}, "nope"]}) == ["load_skill"]
    hist = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [{"type": "text", "text": "hello"}]},
        {"role": "user", "content": "save"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "x", "input": {}}]},
    ]
    assert consistent_history(hist) == hist[:2]


def test_resolve_context_uses_requested_version_but_latest_memory(hub, agent):
    prod = hub.get_repo(AGENT).ref("production")
    hub.write_file(AGENT, "AGENTS.md", "# Draft\nUnreleased instructions.")
    hub.with_actor("agent:assistant").write_file(AGENT, "memories/user/preferences.md", "- Likes tea\n")

    ctx = resolve_context(hub, AGENT, "production")
    assert ctx.instructions_commit == prod
    assert "Atlas" in ctx.agents_md
    assert ctx.memories == {"memories/user/preferences.md": "- Likes tea\n"}
    assert ctx.memory_commit == hub.get_repo(AGENT).head.commit_hash
    assert {s.name for s in ctx.skills} == {"research-notes", "email-writer"}
    blocks = ctx.system_blocks(["load_skill", "memory_append"])
    assert "cache_control" in blocks[0] and "research-notes" in blocks[0]["text"]
    assert "Likes tea" in blocks[1]["text"]

    latest = resolve_context(hub, AGENT, "latest")
    assert latest.agents_md.startswith("# Draft")


# --------------------------------------------------------------------------- scripted end-to-end
def test_remember_persists_memory_as_agent_commit_and_new_thread_recalls(hub, agent, store):
    thread, events = run(agent, store, "Remember that I prefer short answers")
    ctx_event = of_type(events, "context")[0]
    assert ctx_event["requested_version"] == "latest" and "memory_append" in ctx_event["tools"]

    call = of_type(events, "tool_call")[0]
    assert call["name"] == "memory_append" and call["input"]["path"] == "memories/user/preferences.md"
    result = of_type(events, "tool_result")[0]
    assert not result["is_error"] and result["commit_hash"]
    assert "saved that to `memories/user/preferences.md`" in of_type(events, "message")[-1]["text"]

    # The memory is a commit in the hub, authored by the agent
    head = hub.list_commits(AGENT, limit=1)[0]
    assert head.commit_hash == result["commit_hash"]
    assert head.created_by == "agent:assistant" and head.message.startswith("memory: ")
    assert hub.read_file(AGENT, "memories/user/preferences.md") == "- Prefers short answers\n"

    # Thread transcript + API history persisted in the store backend
    saved = store.get(thread["id"])
    assert saved["title"] == "Remember that I prefer short answers"
    assert [m["role"] for m in saved["api_messages"]] == ["user", "assistant", "user", "assistant"]
    assert [t["role"] for t in saved["transcript"]] == ["user", "tool", "assistant"]

    # A brand-new thread sees the memory (context comes from the hub, not the thread)
    _, events2 = run(agent, store, "hello")
    assert "Keeping it short" in of_type(events2, "message")[0]["text"]


def test_recall_forget_skill_and_time(hub, agent, store):
    thread, _ = run(agent, store, "My name is Ada")
    _, events = run(agent, store, "What do you remember about me?", thread=thread)
    assert of_type(events, "tool_call")[0]["name"] == "memory_list"
    assert "User's name is Ada" in of_type(events, "message")[-1]["text"]

    _, events = run(agent, store, "hi", thread=thread)
    assert of_type(events, "message")[0]["text"].startswith("Hi Ada!")

    _, events = run(agent, store, "forget Ada", thread=thread)
    assert of_type(events, "tool_call")[0]["name"] == "memory_delete"
    assert "memories/user/preferences.md" not in hub.pull_agent(AGENT).files

    _, events = run(agent, store, "Use the research notes skill to compare Postgres and MySQL", thread=thread)
    res = of_type(events, "tool_result")[0]
    assert res["name"] == "load_skill" and "Restate the question" in res["output"]

    _, events = run(agent, store, "what time is it?", thread=thread)
    assert of_type(events, "tool_call")[0]["name"] == "get_current_time"


def test_production_thread_writes_memory_while_human_edits_instructions(hub, agent, store):
    """Memory goes to latest with path rebase; production instructions stay pinned."""
    prod = hub.get_repo(AGENT).ref("production")
    thread = store.create(AGENT, "production")
    # A human edits AGENTS.md on latest after the thread started
    hub.write_file(AGENT, "AGENTS.md", "# Atlas v2\nNew draft.")
    _, events = run(agent, store, "remember that I work at ACME", thread=thread, version="production")
    assert of_type(events, "context")[0]["instructions_commit"] == prod
    assert not of_type(events, "tool_result")[0]["is_error"]
    files = hub.pull_agent(AGENT).files
    assert files["AGENTS.md"].content.startswith("# Atlas v2")  # human edit kept
    assert "Works at ACME" in files["memories/user/preferences.md"].content
    assert hub.get_repo(AGENT).ref("production") == prod  # promotion untouched


def test_tools_json_disables_memory(hub, agent, store):
    hub.write_file(AGENT, "tools.json", json.dumps({"tools": ["load_skill"]}))
    _, events = run(agent, store, "remember that I like jazz")
    assert of_type(events, "context")[0]["tools"] == ["load_skill"]
    assert not of_type(events, "tool_call")
    assert "disabled" in of_type(events, "message")[0]["text"]


# --------------------------------------------------------------------------- HTTP app
def test_http_api_sse_and_webhook_receiver(hub, store):
    settings = Settings(database_url=TEST_DB, seed=True, llm="scripted", scripted_delay=0)
    app = create_app(settings, hub=hub, model=ScriptedModel(delay=0))
    with TestClient(app) as pg:
        assert pg.get("/api/config").json()["llm"] == "scripted"
        seed(hub, AGENT)  # the app seeds in the background; make it deterministic here
        preview = pg.get("/api/context", params={"version": "production"}).json()
        assert preview["agent"] == AGENT and len(preview["skills"]) == 2

        thread = pg.post("/api/threads", json={"version": "latest"}).json()["thread"]
        with pg.stream("POST", f"/api/threads/{thread['id']}/messages", json={"content": "remember that I am a pilot"}) as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            events = [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]
        assert [e["type"] for e in events][0] == "context" and events[-1]["type"] == "done"
        assert any(e["type"] == "tool_result" and e["commit_hash"] for e in events)

        full = pg.get(f"/api/threads/{thread['id']}").json()["thread"]
        assert full["title"] == "remember that I am a pilot" and len(full["transcript"]) == 3
        assert pg.get("/api/threads").json()["threads"][0]["id"] == thread["id"]

        # Webhook receiver: unsigned → 401, signed → stored once (deduped by id)
        events_state = app.state.events
        events_state.secret = "whsec_test"
        body = json.dumps({"id": "evt-1", "type": "context_hub.commit.created.v1", "data": {}}).encode()
        assert pg.post("/webhooks/ctxhub", content=body).status_code == 401
        sig = "sha256=" + hmac.new(b"whsec_test", body, hashlib.sha256).hexdigest()
        for _ in range(2):
            assert pg.post("/webhooks/ctxhub", content=body, headers={"X-Ctxhub-Signature": sig}).status_code == 200
        assert [e["event"]["id"] for e in pg.get("/api/hub-events").json()["events"]] == ["evt-1"]
        assert pg.delete(f"/api/threads/{thread['id']}").status_code == 204


def test_webhook_self_registration(hub):
    from ctxhub_playground.events import HubEvents

    ev = HubEvents()
    ev.register(hub, "http://playground.test/webhooks/ctxhub")
    first_secret = ev.secret
    assert first_secret and ev.status()["registered"]
    ev2 = HubEvents()
    ev2.register(hub, "http://playground.test/webhooks/ctxhub")  # idempotent: reuses the hook
    assert ev2.secret == first_secret and len(hub.list_webhooks()) == 1


# --------------------------------------------------------------------------- Claude adapter (fake client)
def _message(content, stop_reason="end_turn"):
    return BetaMessage.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
    )


class FakeStream:
    def __init__(self, texts, final, raise_value_error=False):
        self.texts, self.final, self.raise_value_error = texts, final, raise_value_error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for t in self.texts:
            yield SimpleNamespace(type="text", text=t)
        if self.raise_value_error:
            raise ValueError("bad partial json")

    def get_final_message(self):
        return self.final


class FakeAnthropic:
    def __init__(self, streams):
        self.streams = list(streams)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **params):
        self.calls.append(copy.deepcopy(params))
        return self.streams.pop(0)


def test_claude_adapter_drives_tool_loop(hub, store):
    seed(hub, AGENT)
    fake = FakeAnthropic(
        [
            FakeStream(["Saving "], None, raise_value_error=True),  # retried once
            FakeStream(
                ["Let me save that."],
                _message(
                    [
                        {"type": "thinking", "thinking": "", "signature": "sig"},
                        {"type": "text", "text": "Let me save that."},
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "memory_append",
                            "input": {"path": "memories/user/preferences.md", "text": "- Likes jazz", "reason": "user taste"},
                        },
                    ],
                    stop_reason="tool_use",
                ),
            ),
            FakeStream(["Saved!"], _message([{"type": "text", "text": "Saved!"}])),
        ]
    )
    model = ClaudeModel(client=fake, model="claude-opus-5-5", effort="medium")
    ag = Agent(hub, store, model)
    _, events = run(ag, store, "I like jazz")

    types = [e["type"] for e in events]
    assert "text_reset" in types and types[-1] == "done"
    assert of_type(events, "tool_result")[0]["commit_hash"]
    assert hub.read_file(AGENT, "memories/user/preferences.md") == "- Likes jazz\n"

    first = fake.calls[0]
    assert first["model"] == "claude-opus-5-5" and first["thinking"] == {"type": "adaptive"}
    assert first["output_config"] == {"effort": "medium"} and first["fallbacks"] == "default"
    assert all(t["eager_input_streaming"] for t in first["tools"])
    # The third request echoes the assistant turn (incl. thinking) and the tool result
    third = fake.calls[2]["messages"]
    assert third[-2]["content"][0]["type"] == "thinking"
    assert third[-1]["content"][0]["type"] == "tool_result" and third[-1]["content"][0]["tool_use_id"] == "toolu_1"


def test_claude_refusal_and_invalid_tool_input(hub, store):
    seed(hub, AGENT)
    refusal = _message([], stop_reason="refusal")
    bad_input = _message(
        [{"type": "tool_use", "id": "t1", "name": "memory_write", "input": {"path": "memories/x.md"}}], stop_reason="tool_use"
    )
    fake = FakeAnthropic([FakeStream([], refusal), FakeStream([], bad_input), FakeStream(["ok"], _message([{"type": "text", "text": "ok"}]))])
    ag = Agent(hub, store, ClaudeModel(client=fake))
    thread, events = run(ag, store, "do something")
    assert "declined" in of_type(events, "error")[0]["message"]
    assert store.get(thread["id"])["api_messages"] == []  # refused turn not replayed later

    _, events = run(ag, store, "write memory", thread=thread)
    res = of_type(events, "tool_result")[0]
    assert res["is_error"] and "INVALID_INPUT" in res["output"]


def test_echo_safe_content_after_fallback():
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "a"},
        {"type": "text", "text": "partial"},
        {"type": "tool_use", "id": "x", "name": "n", "input": {}},
        {"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}},
        {"type": "thinking", "thinking": "", "signature": "b"},
        {"type": "text", "text": "rest"},
    ]
    assert [b["type"] for b in echo_safe_content(blocks)] == ["text", "fallback", "thinking", "text"]
    assert echo_safe_content(blocks[:3]) == blocks[:3]
