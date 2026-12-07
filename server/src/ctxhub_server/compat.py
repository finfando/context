"""LangSmith-compatible API subset, mounted at ``/langsmith``.

Implements exactly the endpoints the ``langsmith`` Python SDK's Context Hub
methods call (``push_agent``/``pull_agent``/``push_skill``/``pull_skill``/
``list_agents``/``list_skills``/``delete_*``/``*_exists``), so that::

    Client(api_url="http://localhost:8000/langsmith", api_key="...")

works against ctxhub unchanged.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from .auth import actor, require_auth
from .errors import NotFound
from .schemas import EntryIn, entry_from_in
from .service import HubService

router = APIRouter(prefix="/langsmith", dependencies=[Depends(require_auth)], tags=["langsmith-compat"])

_TENANT_ID = uuid.UUID("00000000-0000-4000-8000-000000000c7c")
_STARTED = datetime.now(UTC)


def _hub(request: Request) -> HubService:
    return request.app.state.hub


def _tx(request: Request):
    return request.app.state.db.transaction()


def _prompt(repo: dict[str, Any]) -> dict[str, Any]:
    """Shape of ``langsmith.schemas.Prompt``."""
    return {
        "repo_handle": repo["handle"],
        "repo_type": repo["repo_type"],
        "description": repo["description"],
        "readme": repo["readme"],
        "id": str(repo["id"]),
        "tenant_id": str(_TENANT_ID),
        "created_at": repo["created_at"],
        "updated_at": repo["updated_at"],
        "is_public": repo["is_public"],
        "is_archived": repo["is_archived"],
        "tags": repo["tags"],
        "original_repo_id": None,
        "upstream_repo_id": None,
        "owner": repo["owner"],
        "full_name": f"{repo['owner']}/{repo['handle']}",
        "num_likes": 0,
        "num_downloads": 0,
        "num_views": 0,
        "liked_by_auth_user": False,
        "last_commit_hash": repo.get("head_commit_hash"),
        "num_commits": repo["num_commits"],
        "original_repo_full_name": None,
        "upstream_repo_full_name": None,
    }


@router.get("/settings")
def settings(request: Request) -> dict[str, Any]:
    owner = request.app.state.settings.default_owner
    return {"id": str(_TENANT_ID), "display_name": owner, "tenant_handle": owner, "created_at": _STARTED}


@router.get("/info")
def info(request: Request) -> dict[str, Any]:
    return {"version": f"ctxhub-{request.app.version}", "instance_flags": {}, "batch_ingest_config": {}}


class _CreateRepo(BaseModel):
    repo_handle: str
    repo_type: str = "agent"
    is_public: bool = False
    description: str | None = None
    readme: str | None = None
    tags: list[str] | None = None


class _PatchRepo(BaseModel):
    description: str | None = None
    readme: str | None = None
    tags: list[str] | None = None
    is_public: bool | None = None
    is_archived: bool | None = None


@router.get("/repos")
@router.get("/repos/", include_in_schema=False)
def list_repos(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    repo_type: str | None = None,
    is_archived: str | None = "false",
    is_public: str | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    def as_bool(v: str | None) -> bool | None:
        return None if v is None else v.lower() == "true"

    with _tx(request) as conn:
        rows, total = _hub(request).list_repos(
            conn,
            repo_type=repo_type if repo_type in ("agent", "skill") else None,
            query=query,
            is_archived=as_bool(is_archived),
            is_public=as_bool(is_public),
            limit=limit,
            offset=offset,
        )
    return {"repos": [_prompt(r) for r in rows], "total": total}


@router.post("/repos")
@router.post("/repos/", include_in_schema=False)
def create_repo(body: _CreateRepo, request: Request) -> dict[str, Any]:
    with _tx(request) as conn:
        repo = _hub(request).create_repo(
            conn,
            owner=None,
            handle=body.repo_handle,
            repo_type=body.repo_type,  # type: ignore[arg-type]
            description=body.description or "",
            readme=body.readme or "",
            tags=body.tags or [],
            is_public=body.is_public,
        )
    return {"repo": _prompt(repo)}


@router.get("/repos/{owner}/{name}")
def get_repo(owner: str, name: str, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.repo_details(conn, hub.get_repo(conn, owner, name))
    return {"repo": _prompt(repo)}


@router.patch("/repos/{owner}/{name}")
def patch_repo(owner: str, name: str, body: _PatchRepo, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.update_repo(conn, hub.get_repo(conn, owner, name), **body.model_dump())
        repo = hub.repo_details(conn, repo)
    return {"repo": _prompt(repo)}


@router.delete("/repos/{owner}/{name}")
def delete_repo(owner: str, name: str, request: Request) -> Response:
    hub = _hub(request)
    with _tx(request) as conn:
        hub.delete_repo(conn, hub.get_repo(conn, owner, name))
    return Response(status_code=204)


# ----------------------------------------------------------------- hub directories
_DIR = "/v1/platform/hub/repos/{owner}/{name}/directories"


def _link_out(entry: dict[str, Any]) -> dict[str, Any]:
    if entry["type"] == "file":
        return entry
    return {
        "type": entry["type"],
        "repo_handle": entry["repo_handle"],
        "owner": entry["owner"],
        "commit_hash": entry["commit_hash"],
        "commit_id": str(entry["commit_id"]) if entry.get("commit_id") else None,
    }


@router.get(_DIR)
def pull_directory(
    owner: str,
    name: str,
    request: Request,
    repo_type: str | None = None,
    commit: str | None = None,
) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, name)
        if repo_type and repo["repo_type"] != repo_type:
            raise NotFound(f"{repo['owner']}/{repo['handle']} is a {repo['repo_type']}, not a {repo_type}.")
        resolved, files = hub.directory(conn, repo, commit)
    return {
        "commit_id": str(resolved["id"]),
        "commit_hash": resolved["commit_hash"],
        "files": {p: _link_out(e) for p, e in files.items()},
    }


class _DirectoryCommit(BaseModel):
    files: dict[str, EntryIn | None]
    parent_commit: str | None = None


@router.post(_DIR + "/commits")
def push_directory(owner: str, name: str, body: _DirectoryCommit, request: Request) -> dict[str, Any]:
    hub = _hub(request)
    with _tx(request) as conn:
        repo = hub.get_repo(conn, owner, name)
        result = hub.create_commit(
            conn,
            repo,
            {p: entry_from_in(e) for p, e in body.files.items()},
            parent_commit=body.parent_commit,
            message="Pushed via langsmith SDK",
            actor=actor(request),
        )
    c = result.commit
    return {"commit": {"id": str(c["id"]), "commit_hash": c["commit_hash"], "created_at": c["created_at"]}}


@router.delete(_DIR)
def delete_directory(owner: str, name: str, request: Request) -> Response:
    hub = _hub(request)
    with _tx(request) as conn:
        hub.delete_repo(conn, hub.get_repo(conn, owner, name))
    return Response(status_code=204)
