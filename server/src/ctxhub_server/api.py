"""Native REST API, mounted at ``/api/v1``."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from . import webhooks
from .auth import actor, require_auth
from .errors import NotFound, ValidationFailed
from .schemas import (
    CommitIn,
    RepoCreateIn,
    RepoPatchIn,
    RestoreIn,
    TagIn,
    WebhookIn,
    WebhookPatchIn,
    commit_out,
    entry_from_in,
    repo_out,
    webhook_out,
)
from .service import HubService

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_auth)])


def _hub(request: Request) -> HubService:
    return request.app.state.hub


def _tx(request: Request):
    return request.app.state.db.transaction()


# --------------------------------------------------------------------------- info
@router.get("/info", tags=["meta"])
def info(request: Request) -> dict[str, Any]:
    s = request.app.state.settings
    return {
        "name": "ctxhub",
        "version": request.app.version,
        "default_owner": s.default_owner,
        "environments": s.environment_list,
        "auth_enabled": s.auth_enabled,
        "public_url": s.public_url,
        "limits": {"max_file_bytes": s.max_file_bytes, "max_tree_entries": s.max_tree_entries},
    }


# --------------------------------------------------------------------------- repos
@router.get("/repos", tags=["repos"])
def list_repos(
    request: Request,
    repo_type: Literal["agent", "skill"] | None = None,
    query: str | None = None,
    owner: str | None = None,
    is_archived: bool | None = False,
    is_public: bool | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    with _tx(request) as conn:
        rows, total = _hub(request).list_repos(
            conn,
            repo_type=repo_type,
            query=query,
            owner=owner,
            is_archived=is_archived,
            is_public=is_public,
            limit=limit,
            offset=offset,
        )
    return {"repos": [repo_out(r) for r in rows], "total": total}


@router.post("/repos", status_code=201, tags=["repos"])
def create_repo(body: RepoCreateIn, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.create_repo(
            conn,
            owner=body.owner,
            handle=body.repo_handle,
            repo_type=body.repo_type,
            description=body.description,
            readme=body.readme,
            tags=body.tags,
            is_public=body.is_public,
        )
        commit = None
        if body.files:
            result = hub.create_commit(
                conn,
                repo,
                {p: entry_from_in(e) for p, e in body.files.items()},
                message=body.message or "Initial commit",
                actor=actor(request),
            )
            commit = commit_out(result.commit)
        repo = hub.get_repo(conn, repo["owner"], repo["handle"])
        return {"repo": repo_out(hub.repo_details(conn, repo)), "commit": commit}


@router.get("/repos/{owner}/{handle}", tags=["repos"])
def get_repo(owner: str, handle: str, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, handle)
        return {"repo": repo_out(hub.repo_details(conn, repo))}


@router.patch("/repos/{owner}/{handle}", tags=["repos"])
def patch_repo(owner: str, handle: str, body: RepoPatchIn, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.update_repo(conn, hub.get_repo(conn, owner, handle), **body.model_dump())
        return {"repo": repo_out(hub.repo_details(conn, repo))}


@router.delete("/repos/{owner}/{handle}", status_code=204, tags=["repos"])
def delete_repo(owner: str, handle: str, request: Request) -> Response:
    hub = _hub(request)
    with _tx(request) as conn:
        hub.delete_repo(conn, hub.get_repo(conn, owner, handle))
    return Response(status_code=204)


@router.get("/repos/{owner}/{handle}/dependents", tags=["repos"])
def dependents(owner: str, handle: str, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        return {"dependents": hub.dependents(conn, hub.get_repo(conn, owner, handle))}


# --------------------------------------------------------------------------- commits
@router.get("/repos/{owner}/{handle}/commits", tags=["commits"])
def list_commits(
    owner: str,
    handle: str,
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        rows, total = hub.list_commits(conn, hub.get_repo(conn, owner, handle), limit=limit, offset=offset)
    return {"commits": [commit_out(c) for c in rows], "total": total}


@router.get("/repos/{owner}/{handle}/commits/{ref}", tags=["commits"])
def get_commit(owner: str, handle: str, ref: str, request: Request) -> dict[str, Any]:
    """A commit (by hash prefix, tag or ``latest``) with its tree listing (no contents)."""
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, handle)
        commit = hub.resolve_version(conn, repo, ref)
        commit["tags"] = hub.tags_by_commit(conn, repo).get(commit["id"], [])
        return {"commit": commit_out(commit), "entries": hub.tree_listing(conn, commit)}


@router.post("/repos/{owner}/{handle}/commits", status_code=201, tags=["commits"])
def create_commit(owner: str, handle: str, body: CommitIn, request: Request, response: Response) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, handle)
        result = hub.create_commit(
            conn,
            repo,
            {p: entry_from_in(e) for p, e in body.files.items()},
            parent_commit=body.parent_commit,
            message=body.message,
            actor=actor(request),
            rebase=body.rebase,
        )
    if not result.created:
        response.status_code = 200
    return {
        "commit": commit_out(result.commit),
        "created": result.created,
        "rebased": result.rebased,
        "url": hub.commit_url(repo, result.commit["commit_hash"]),
    }


@router.get("/repos/{owner}/{handle}/directories", tags=["commits"])
def pull_directory(
    owner: str,
    handle: str,
    request: Request,
    version: str | None = Query(None, description="latest (default), tag, or commit hash prefix"),
    flatten: bool = Query(False, description="Inline linked repos' files under the link path."),
    prefix: str | None = Query(None, description="Only return paths under this prefix."),
) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, handle)
        base = {"owner": repo["owner"], "repo_handle": repo["handle"], "repo_type": repo["repo_type"]}
        if flatten:
            commit, files, links = hub.flatten(conn, repo, version, prefix=prefix)
            return {**base, "commit_id": commit["id"], "commit_hash": commit["commit_hash"], "files": files, "links": links}
        commit, files = hub.directory(conn, repo, version, prefix=prefix)
        return {**base, "commit_id": commit["id"], "commit_hash": commit["commit_hash"], "files": files}


@router.get("/repos/{owner}/{handle}/files/{path:path}", tags=["commits"])
def read_file(owner: str, handle: str, path: str, request: Request, version: str | None = None) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        commit, content = hub.read_file(conn, hub.get_repo(conn, owner, handle), version, path)
    return {"path": path, "content": content, "commit_hash": commit["commit_hash"]}


@router.get("/repos/{owner}/{handle}/diff", tags=["commits"])
def diff(
    owner: str,
    handle: str,
    request: Request,
    to: str | None = Query(None, description="Target version (default latest)."),
    from_: str | None = Query(None, alias="from", description="Base version (default: parent of `to`)."),
) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, handle)
        from_commit, to_commit, changes = hub.diff(conn, repo, from_, to)
    return {
        "from": commit_out(from_commit) if from_commit else None,
        "to": commit_out(to_commit),
        "changes": changes,
    }


@router.post("/repos/{owner}/{handle}/restore", status_code=201, tags=["commits"])
def restore(owner: str, handle: str, body: RestoreIn, request: Request, response: Response) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, handle)
        keep = body.keep_prefixes
        if keep is None:
            keep = ["memories"] if repo["repo_type"] == "agent" else []
        result = hub.restore(conn, repo, body.commit, keep_prefixes=keep, actor=actor(request), message=body.message)
    if not result.created:
        response.status_code = 200
    return {"commit": commit_out(result.commit), "created": result.created, "kept_prefixes": keep}


# --------------------------------------------------------------------------- tags
@router.get("/repos/{owner}/{handle}/tags", tags=["tags"])
def list_tags(owner: str, handle: str, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        return {"tags": hub.list_tags(conn, hub.get_repo(conn, owner, handle))}


@router.put("/repos/{owner}/{handle}/tags/{name}", tags=["tags"])
def set_tag(owner: str, handle: str, name: str, body: TagIn, request: Request) -> dict[str, Any]:
    """Create or move a tag. Environment tags (e.g. ``production``) = promotion."""
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, handle)
        return {"tag": hub.set_tag(conn, repo, name, body.commit, actor(request))}


@router.delete("/repos/{owner}/{handle}/tags/{name}", status_code=204, tags=["tags"])
def delete_tag(owner: str, handle: str, name: str, request: Request) -> Response:
    hub = _hub(request)
    with _tx(request) as conn:
        hub.delete_tag(conn, hub.get_repo(conn, owner, handle), name, actor(request))
    return Response(status_code=204)


@router.get("/repos/{owner}/{handle}/tag-events", tags=["tags"])
def tag_events(owner: str, handle: str, request: Request, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        return {"events": hub.tag_events(conn, hub.get_repo(conn, owner, handle), limit)}


# --------------------------------------------------------------------------- search
@router.get("/search", tags=["repos"])
def search(request: Request, q: str = Query(..., min_length=2), limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    with _tx(request) as conn:
        return {"results": _hub(request).search(conn, q, limit)}


# --------------------------------------------------------------------------- webhooks
def _get_hook(conn, hook_id: uuid.UUID) -> dict[str, Any]:
    hook = conn.execute("SELECT * FROM webhooks WHERE id = %s", (hook_id,)).fetchone()
    if hook is None:
        raise NotFound(f"Webhook {hook_id} not found.")
    return hook


def _check_hook_input(url: str | None, repo_filter: str | None) -> None:
    if url is not None and not url.startswith(("http://", "https://")):
        raise ValidationFailed("Webhook url must start with http:// or https://.")
    if repo_filter and repo_filter.count("/") != 1:
        raise ValidationFailed("repo_filter must look like 'owner/handle'.")


@router.get("/webhooks", tags=["webhooks"])
def list_webhooks(request: Request) -> dict[str, Any]:
    with _tx(request) as conn:
        rows = conn.execute("SELECT * FROM webhooks ORDER BY created_at").fetchall()
    return {"webhooks": [webhook_out(h) for h in rows]}


@router.post("/webhooks", status_code=201, tags=["webhooks"])
def create_webhook(body: WebhookIn, request: Request) -> dict[str, Any]:
    """Create a webhook. The response is the only one (besides /secret) that reveals the secret."""
    _check_hook_input(body.url, body.repo_filter)
    with _tx(request) as conn:
        hook = webhooks.create_webhook(
            conn, url=body.url, headers=body.headers, repo_filter=body.repo_filter, description=body.description
        )
    return {"webhook": webhook_out(hook, reveal=True)}


@router.get("/webhooks/{hook_id}", tags=["webhooks"])
def get_webhook(hook_id: uuid.UUID, request: Request) -> dict[str, Any]:
    with _tx(request) as conn:
        return {"webhook": webhook_out(_get_hook(conn, hook_id))}


@router.get("/webhooks/{hook_id}/secret", tags=["webhooks"])
def reveal_webhook(hook_id: uuid.UUID, request: Request) -> dict[str, Any]:
    with _tx(request) as conn:
        return {"webhook": webhook_out(_get_hook(conn, hook_id), reveal=True)}


@router.patch("/webhooks/{hook_id}", tags=["webhooks"])
def patch_webhook(hook_id: uuid.UUID, body: WebhookPatchIn, request: Request) -> dict[str, Any]:
    _check_hook_input(body.url, body.repo_filter)
    with _tx(request) as conn:
        _get_hook(conn, hook_id)
        hook = webhooks.update_webhook(conn, hook_id, **body.model_dump())
    return {"webhook": webhook_out(hook)}


@router.post("/webhooks/{hook_id}/roll-secret", tags=["webhooks"])
def roll_webhook_secret(hook_id: uuid.UUID, request: Request) -> dict[str, Any]:
    with _tx(request) as conn:
        _get_hook(conn, hook_id)
        return {"webhook": webhook_out(webhooks.roll_secret(conn, hook_id), reveal=True)}


@router.post("/webhooks/{hook_id}/ping", status_code=202, tags=["webhooks"])
def ping_webhook(hook_id: uuid.UUID, request: Request) -> dict[str, Any]:
    with _tx(request) as conn:
        _get_hook(conn, hook_id)
        event_id = webhooks.enqueue_ping(conn, hook_id)
    return {"event_id": event_id}


@router.delete("/webhooks/{hook_id}", status_code=204, tags=["webhooks"])
def delete_webhook(hook_id: uuid.UUID, request: Request) -> Response:
    with _tx(request) as conn:
        _get_hook(conn, hook_id)
        conn.execute("DELETE FROM webhooks WHERE id = %s", (hook_id,))
    return Response(status_code=204)


@router.get("/webhooks/{hook_id}/deliveries", tags=["webhooks"])
def list_deliveries(hook_id: uuid.UUID, request: Request, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    with _tx(request) as conn:
        _get_hook(conn, hook_id)
        rows = conn.execute(
            """
            SELECT id, event_id, event_type, status, attempts, last_status_code, last_error,
                   created_at, updated_at, next_attempt_at
            FROM webhook_deliveries WHERE webhook_id = %s ORDER BY created_at DESC LIMIT %s
            """,
            (hook_id, limit),
        ).fetchall()
    return {"deliveries": rows}
