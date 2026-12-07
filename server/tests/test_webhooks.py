"""Webhook outbox + delivery tests against a real local HTTP receiver."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
from ctxhub_server import webhooks


class Receiver:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.fail_next = 0
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                receiver.requests.append({"headers": dict(self.headers), "body": body})
                status = 500 if receiver.fail_next > 0 else 200
                receiver.fail_next -= 1
                self.send_response(status)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture()
def receiver():
    r = Receiver()
    yield r
    r.server.shutdown()


def _deliver(hub_app, rounds=1):
    with httpx.Client(timeout=5) as http:
        for _ in range(rounds):
            webhooks.deliver_due(hub_app.state.db, http)


def _make_due_now(hub_app):
    with hub_app.state.db.transaction() as conn:
        conn.execute("UPDATE webhook_deliveries SET next_attempt_at = now() WHERE status = 'pending'")


def test_commit_event_is_signed_and_delivered(client, hub_app, receiver):
    hook = client.post(
        "/api/v1/webhooks", json={"url": receiver.url, "headers": {"Authorization": "Bearer abc", "Content-Type": "evil"}}
    ).json()["webhook"]
    assert hook["secret"].startswith("whsec_")
    assert hook["header_names"] == ["Authorization"]  # protected headers are dropped

    client.post(
        "/api/v1/repos",
        json={"repo_handle": "assistant", "repo_type": "agent", "files": {"AGENTS.md": {"content": "x"}}},
    )
    _deliver(hub_app)

    assert len(receiver.requests) == 1
    req = receiver.requests[0]
    assert webhooks.verify(hook["secret"], req["body"], req["headers"]["X-Ctxhub-Signature"])
    assert req["headers"]["Authorization"] == "Bearer abc"
    assert req["headers"]["Content-Type"] == "application/json"
    event = json.loads(req["body"])
    assert event["type"] == "context_hub.commit.created.v1"
    assert req["headers"]["X-Ctxhub-Delivery"] == event["id"]
    c = event["data"]["commit"]
    assert c["repo_handle"] == "assistant" and c["repo_type"] == "agent"
    assert c["files_changed"] == [{"path": "AGENTS.md", "action": "added"}]
    assert "parent_commit_hash" not in c  # initial commit
    assert c["url"].startswith("http://ui.test/hub/default/assistant?commit=")

    deliveries = client.get(f"/api/v1/webhooks/{hook['id']}/deliveries").json()["deliveries"]
    assert deliveries[0]["status"] == "succeeded" and deliveries[0]["attempts"] == 1

    # Listing hides the secret; /secret reveals it
    listed = client.get("/api/v1/webhooks").json()["webhooks"][0]
    assert listed["secret"] is None and listed["secret_preview"].endswith(hook["secret"][-4:])
    assert client.get(f"/api/v1/webhooks/{hook['id']}/secret").json()["webhook"]["secret"] == hook["secret"]


def test_retry_then_success_keeps_event_id(client, hub_app, receiver):
    client.post("/api/v1/webhooks", json={"url": receiver.url})
    receiver.fail_next = 2
    client.post("/api/v1/repos", json={"repo_handle": "a", "repo_type": "skill", "files": {"SKILL.md": {"content": "x"}}})
    for _ in range(3):
        _deliver(hub_app)
        _make_due_now(hub_app)
    assert len(receiver.requests) == 3
    ids = {json.loads(r["body"])["id"] for r in receiver.requests}
    bodies = {r["body"] for r in receiver.requests}
    assert len(ids) == 1 and len(bodies) == 1  # byte-identical retries


def test_gives_up_after_max_attempts_and_repo_filter(client, hub_app, receiver):
    filtered = client.post("/api/v1/webhooks", json={"url": receiver.url, "repo_filter": "default/other"}).json()["webhook"]
    receiver.fail_next = 99
    hook = client.post("/api/v1/webhooks", json={"url": receiver.url}).json()["webhook"]
    client.post("/api/v1/repos", json={"repo_handle": "a", "repo_type": "skill", "files": {"SKILL.md": {"content": "x"}}})
    for _ in range(webhooks.MAX_ATTEMPTS + 1):
        _deliver(hub_app)
        _make_due_now(hub_app)
    d = client.get(f"/api/v1/webhooks/{hook['id']}/deliveries").json()["deliveries"][0]
    assert d["status"] == "failed" and d["attempts"] == webhooks.MAX_ATTEMPTS and d["last_status_code"] == 500
    assert client.get(f"/api/v1/webhooks/{filtered['id']}/deliveries").json()["deliveries"] == []


def test_ping_and_roll_secret(client, hub_app, receiver):
    hook = client.post("/api/v1/webhooks", json={"url": receiver.url}).json()["webhook"]
    rolled = client.post(f"/api/v1/webhooks/{hook['id']}/roll-secret").json()["webhook"]
    assert rolled["secret"] != hook["secret"]
    client.post(f"/api/v1/webhooks/{hook['id']}/ping")
    _deliver(hub_app)
    req = receiver.requests[0]
    assert json.loads(req["body"])["type"] == "ping"
    assert webhooks.verify(rolled["secret"], req["body"], req["headers"]["X-Ctxhub-Signature"])
    assert not webhooks.verify(hook["secret"], req["body"], req["headers"]["X-Ctxhub-Signature"])

    assert client.post("/api/v1/webhooks", json={"url": "ftp://x"}).status_code == 422
    assert client.delete(f"/api/v1/webhooks/{hook['id']}").status_code == 204
