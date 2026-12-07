"""Synchronous HTTP client for the ctxhub API."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any, Literal
from urllib.parse import quote

import httpx

from . import __version__
from .errors import ConflictError, CtxhubError, NotFoundError, error_for
from .identifiers import Identifier, parse_identifier
from .schemas import (
    AgentContext,
    AgentEntry,
    Commit,
    CommitResult,
    Diff,
    FileEntry,
    FlatContext,
    Ref,
    Repo,
    RepoList,
    SkillContext,
    SkillEntry,
    TreeItem,
    Webhook,
    entry_payload,
)

RepoType = Literal["agent", "skill"]
EntryLike = FileEntry | AgentEntry | SkillEntry | str | None
DEFAULT_URL = "http://localhost:8000"


def _to_entry(value: EntryLike) -> FileEntry | AgentEntry | SkillEntry | None:
    """Plain strings are shorthand for file entries."""
    if isinstance(value, str):
        return FileEntry(content=value)
    return value


class Client:
    """Client for a ctxhub server.

    Method names mirror the LangSmith SDK's Context Hub methods
    (``push_agent``, ``pull_agent``, ``list_agents``, ...), plus history,
    tags/environments, diff, restore, flattening and webhooks.

    Args:
        api_url: Server URL (default ``$CTXHUB_API_URL`` or ``http://localhost:8000``).
        api_key: API key (default ``$CTXHUB_API_KEY``); omit for dev mode servers.
        actor: Recorded as the commit author (``X-Ctxhub-Actor``), e.g. ``"agent:assistant"``.
        http_client: Bring your own ``httpx.Client`` (its ``base_url`` is used).
    """

    def __init__(
        self,
        api_url: str | None = None,
        api_key: str | None = None,
        *,
        actor: str | None = None,
        timeout: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_url = (api_url or os.environ.get("CTXHUB_API_URL") or DEFAULT_URL).rstrip("/")
        api_key = api_key or os.environ.get("CTXHUB_API_KEY")
        headers = {"User-Agent": f"ctxhub-python/{__version__}"}
        if api_key:
            headers["X-API-Key"] = api_key
        if actor:
            headers["X-Ctxhub-Actor"] = actor
        if http_client is not None:
            self._http = http_client
            self._owns_http = False
            self._headers = headers
        else:
            self._http = httpx.Client(base_url=self.api_url, timeout=timeout, headers=headers)
            self._owns_http = True
            self._headers = {}

    # ------------------------------------------------------------------ plumbing
    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def with_actor(self, actor: str) -> Client:
        """A client sharing this one's connection but committing as ``actor``."""
        clone = object.__new__(Client)
        clone.__dict__.update(self.__dict__)
        clone._headers = {**self._headers, "X-Ctxhub-Actor": actor}
        clone._owns_http = False
        return clone

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {**self._headers, **kwargs.pop("headers", {})}
        try:
            resp = self._http.request(method, "/api/v1" + path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise CtxhubError(f"Could not reach ctxhub at {self.api_url}: {exc}") from exc
        if resp.status_code >= 400:
            try:
                payload = resp.json()
            except ValueError:
                payload = {"detail": resp.text}
            detail = payload.get("detail") if isinstance(payload, dict) else payload
            message = detail if isinstance(detail, str) else f"HTTP {resp.status_code}: {detail}"
            raise error_for(resp.status_code, message, payload if isinstance(payload, dict) else {})
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    @staticmethod
    def _id(identifier: str | Identifier) -> Identifier:
        return identifier if isinstance(identifier, Identifier) else parse_identifier(identifier)

    @staticmethod
    def _repo_path(ident: Identifier) -> str:
        return f"/repos/{quote(ident.owner)}/{quote(ident.name)}"

    # ------------------------------------------------------------------ repos
    def get_repo(self, identifier: str) -> Repo:
        ident = self._id(identifier)
        return Repo.model_validate(self._request("GET", self._repo_path(ident))["repo"])

    def repo_exists(self, identifier: str, repo_type: RepoType | None = None) -> bool:
        try:
            repo = self.get_repo(identifier)
        except NotFoundError:
            return False
        return repo_type is None or repo.repo_type == repo_type

    def agent_exists(self, identifier: str) -> bool:
        return self.repo_exists(identifier, "agent")

    def skill_exists(self, identifier: str) -> bool:
        return self.repo_exists(identifier, "skill")

    def create_repo(
        self,
        identifier: str,
        repo_type: RepoType,
        *,
        description: str = "",
        readme: str = "",
        tags: Sequence[str] = (),
        is_public: bool = False,
    ) -> Repo:
        ident = self._id(identifier)
        body = {
            "owner": None if ident.owner == "-" else ident.owner,
            "repo_handle": ident.name,
            "repo_type": repo_type,
            "description": description,
            "readme": readme,
            "tags": list(tags),
            "is_public": is_public,
        }
        return Repo.model_validate(self._request("POST", "/repos", json=body)["repo"])

    def update_repo(self, identifier: str, **fields: Any) -> Repo:
        ident = self._id(identifier)
        body = {k: v for k, v in fields.items() if v is not None}
        return Repo.model_validate(self._request("PATCH", self._repo_path(ident), json=body)["repo"])

    def delete_repo(self, identifier: str) -> None:
        self._request("DELETE", self._repo_path(self._id(identifier)))

    delete_agent = delete_repo
    delete_skill = delete_repo

    def list_repos(
        self,
        repo_type: RepoType | None = None,
        *,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
        is_public: bool | None = None,
        is_archived: bool | None = False,
    ) -> RepoList:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if repo_type:
            params["repo_type"] = repo_type
        if query:
            params["query"] = query
        if is_public is not None:
            params["is_public"] = is_public
        if is_archived is not None:
            params["is_archived"] = is_archived
        return RepoList.model_validate(self._request("GET", "/repos", params=params))

    def list_agents(self, **kwargs: Any) -> RepoList:
        return self.list_repos("agent", **kwargs)

    def list_skills(self, **kwargs: Any) -> RepoList:
        return self.list_repos("skill", **kwargs)

    # ------------------------------------------------------------------ push / pull
    def commit(
        self,
        identifier: str,
        files: Mapping[str, EntryLike],
        *,
        parent_commit: str | None = None,
        message: str = "",
        rebase: bool = False,
    ) -> CommitResult:
        """Create a commit from a patch: path → entry (``None`` deletes the path)."""
        ident = self._id(identifier)
        body = {
            "files": {p: entry_payload(_to_entry(e)) for p, e in files.items()},
            "parent_commit": parent_commit,
            "message": message,
            "rebase": rebase,
        }
        return CommitResult.model_validate(self._request("POST", self._repo_path(ident) + "/commits", json=body))

    def _push(
        self,
        identifier: str,
        repo_type: RepoType,
        *,
        files: Mapping[str, EntryLike],
        parent_commit: str | None,
        description: str | None,
        readme: str | None,
        tags: Sequence[str] | None,
        is_public: bool | None,
        message: str,
        rebase: bool,
    ) -> CommitResult | None:
        ident = self._id(identifier)
        try:
            repo = self.get_repo(ident.path)
        except NotFoundError:
            repo = self.create_repo(
                ident.path,
                repo_type,
                description=description or "",
                readme=readme or "",
                tags=tags or (),
                is_public=bool(is_public),
            )
        else:
            if repo.repo_type != repo_type:
                raise CtxhubError(f"{repo.full_name} is a {repo.repo_type}, not a {repo_type}.")
            if any(v is not None for v in (description, readme, tags, is_public)):
                self.update_repo(
                    ident.path, description=description, readme=readme,
                    tags=list(tags) if tags is not None else None, is_public=is_public,
                )
        if not files:
            return None
        return self.commit(ident.path, files, parent_commit=parent_commit, message=message, rebase=rebase)

    def push_agent(
        self,
        identifier: str,
        *,
        files: Mapping[str, EntryLike],
        parent_commit: str | None = None,
        description: str | None = None,
        readme: str | None = None,
        tags: Sequence[str] | None = None,
        is_public: bool | None = None,
        message: str = "",
        rebase: bool = False,
    ) -> CommitResult | None:
        """Push an agent, creating the repo if it does not exist."""
        return self._push(
            identifier, "agent", files=files, parent_commit=parent_commit, description=description,
            readme=readme, tags=tags, is_public=is_public, message=message, rebase=rebase,
        )

    def push_skill(
        self,
        identifier: str,
        *,
        files: Mapping[str, EntryLike],
        parent_commit: str | None = None,
        description: str | None = None,
        readme: str | None = None,
        tags: Sequence[str] | None = None,
        is_public: bool | None = None,
        message: str = "",
        rebase: bool = False,
    ) -> CommitResult | None:
        """Push a skill, creating the repo if it does not exist."""
        return self._push(
            identifier, "skill", files=files, parent_commit=parent_commit, description=description,
            readme=readme, tags=tags, is_public=is_public, message=message, rebase=rebase,
        )

    def _directory(self, identifier: str, version: str | None, **params: Any) -> dict[str, Any]:
        ident = self._id(identifier)
        version = version or ident.version
        if version:
            params["version"] = version
        return self._request("GET", self._repo_path(ident) + "/directories", params=params)

    def pull_agent(self, identifier: str, *, version: str | None = None, prefix: str | None = None) -> AgentContext:
        """Pull an agent snapshot (``version``: tag or commit hash; overrides ``:version``)."""
        params = {"prefix": prefix} if prefix else {}
        return AgentContext.model_validate(self._directory(identifier, version, **params))

    def pull_skill(self, identifier: str, *, version: str | None = None, prefix: str | None = None) -> SkillContext:
        params = {"prefix": prefix} if prefix else {}
        return SkillContext.model_validate(self._directory(identifier, version, **params))

    def pull(self, identifier: str, *, version: str | None = None, prefix: str | None = None) -> FlatContext:
        """Pull a *materialised* snapshot: linked skills/agents are inlined under their link path."""
        params: dict[str, Any] = {"flatten": True}
        if prefix:
            params["prefix"] = prefix
        return FlatContext.model_validate(self._directory(identifier, version, **params))

    # ------------------------------------------------------------------ files
    def read_file(self, identifier: str, path: str, *, version: str | None = None) -> str:
        ident = self._id(identifier)
        params = {"version": version or ident.version} if (version or ident.version) else {}
        data = self._request("GET", self._repo_path(ident) + "/files/" + quote(path.lstrip("/")), params=params)
        return data["content"]

    def write_file(
        self,
        identifier: str,
        path: str,
        content: str,
        *,
        message: str = "",
        parent_commit: str | None = None,
        rebase: bool = True,
    ) -> CommitResult:
        return self.commit(identifier, {path: FileEntry(content=content)}, parent_commit=parent_commit,
                           message=message or f"Update {path}", rebase=rebase)

    def delete_file(
        self, identifier: str, path: str, *, message: str = "", parent_commit: str | None = None, rebase: bool = True
    ) -> CommitResult:
        return self.commit(identifier, {path: None}, parent_commit=parent_commit,
                           message=message or f"Delete {path}", rebase=rebase)

    # ------------------------------------------------------------------ history
    def list_commits(self, identifier: str, *, limit: int = 50, offset: int = 0) -> list[Commit]:
        ident = self._id(identifier)
        data = self._request("GET", self._repo_path(ident) + "/commits", params={"limit": limit, "offset": offset})
        return [Commit.model_validate(c) for c in data["commits"]]

    def get_commit(self, identifier: str, ref: str = "latest") -> tuple[Commit, list[TreeItem]]:
        ident = self._id(identifier)
        data = self._request("GET", self._repo_path(ident) + f"/commits/{quote(ref)}")
        return Commit.model_validate(data["commit"]), [TreeItem.model_validate(e) for e in data["entries"]]

    def diff(self, identifier: str, from_: str | None = None, to: str | None = None) -> Diff:
        ident = self._id(identifier)
        params = {k: v for k, v in {"from": from_, "to": to}.items() if v}
        return Diff.model_validate(self._request("GET", self._repo_path(ident) + "/diff", params=params))

    def restore(
        self,
        identifier: str,
        commit: str,
        *,
        keep_prefixes: Sequence[str] | None = None,
        message: str | None = None,
    ) -> CommitResult:
        """Make ``commit``'s tree the new latest commit (keeps ``memories/`` of agents by default)."""
        ident = self._id(identifier)
        body: dict[str, Any] = {"commit": commit, "message": message}
        if keep_prefixes is not None:
            body["keep_prefixes"] = list(keep_prefixes)
        return CommitResult.model_validate(self._request("POST", self._repo_path(ident) + "/restore", json=body))

    # ------------------------------------------------------------------ tags
    def list_tags(self, identifier: str) -> list[Ref]:
        data = self._request("GET", self._repo_path(self._id(identifier)) + "/tags")
        return [Ref.model_validate(t) for t in data["tags"]]

    def set_tag(self, identifier: str, tag: str, commit: str | None = None) -> Ref:
        ident = self._id(identifier)
        data = self._request("PUT", self._repo_path(ident) + f"/tags/{quote(tag)}", json={"commit": commit})
        return Ref.model_validate(data["tag"])

    def promote(self, identifier: str, environment: str = "production", commit: str | None = None) -> Ref:
        """Point an environment tag (``staging``/``production``) at ``commit`` (default: latest)."""
        return self.set_tag(identifier, environment, commit)

    def delete_tag(self, identifier: str, tag: str) -> None:
        self._request("DELETE", self._repo_path(self._id(identifier)) + f"/tags/{quote(tag)}")

    # ------------------------------------------------------------------ discovery
    def search(self, query: str, *, limit: int = 50) -> list[dict[str, Any]]:
        return self._request("GET", "/search", params={"q": query, "limit": limit})["results"]

    def dependents(self, identifier: str) -> list[dict[str, Any]]:
        return self._request("GET", self._repo_path(self._id(identifier)) + "/dependents")["dependents"]

    def info(self) -> dict[str, Any]:
        return self._request("GET", "/info")

    # ------------------------------------------------------------------ webhooks
    def create_webhook(
        self, url: str, *, headers: Mapping[str, str] | None = None, repo_filter: str | None = None,
        description: str = "",
    ) -> Webhook:
        body = {"url": url, "headers": dict(headers or {}), "repo_filter": repo_filter, "description": description}
        return Webhook.model_validate(self._request("POST", "/webhooks", json=body)["webhook"])

    def list_webhooks(self) -> list[Webhook]:
        return [Webhook.model_validate(h) for h in self._request("GET", "/webhooks")["webhooks"]]

    def get_webhook_secret(self, webhook_id: str) -> str:
        return self._request("GET", f"/webhooks/{webhook_id}/secret")["webhook"]["secret"]

    def delete_webhook(self, webhook_id: str) -> None:
        self._request("DELETE", f"/webhooks/{webhook_id}")


__all__ = ["Client", "ConflictError"]
