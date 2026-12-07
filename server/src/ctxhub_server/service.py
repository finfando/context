"""Core domain logic: repos, commits, trees, links, tags, diff, restore, search.

Every function takes an open psycopg connection that is already inside a
transaction; callers decide transaction boundaries.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

from . import webhooks
from .config import Settings
from .errors import Conflict, NotFound, ValidationFailed
from .validation import (
    HEX_RE,
    check_nesting,
    normalize_path,
    validate_handle,
    validate_tag,
)

EntryType = Literal["file", "agent", "skill"]
RepoType = Literal["agent", "skill"]


# --------------------------------------------------------------------------- entries
@dataclass
class Entry:
    """A tree entry: inline file content (by blob hash) or a link to another repo."""

    type: EntryType
    content: str | None = None
    blob_sha256: str | None = None
    owner: str | None = None
    repo_handle: str | None = None
    commit_hash: str | None = None  # pinned link target; None = follow latest

    @classmethod
    def file(cls, content: str) -> Entry:
        return cls(type="file", content=content, blob_sha256=sha256_text(content))

    def key(self) -> tuple[Any, ...]:
        """Identity used for change detection and commit hashing."""
        if self.type == "file":
            return ("file", self.blob_sha256)
        return (self.type, self.owner, self.repo_handle, self.commit_hash)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_commit_hash(
    parent_hash: str | None,
    tree: dict[str, Entry],
    message: str,
    author: str,
    created_at: datetime,
) -> str:
    payload = {
        "parent": parent_hash,
        "tree": [[path, *entry.key()] for path, entry in sorted(tree.items())],
        "message": message,
        "author": author,
        "created_at": created_at.isoformat(),
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- service
@dataclass
class CommitResult:
    commit: dict[str, Any]
    created: bool
    rebased: bool = False
    files_changed: list[dict[str, str]] = field(default_factory=list)


class HubService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # ------------------------------------------------------------------ owners
    def owner(self, owner: str | None) -> str:
        if owner in (None, "", "-"):
            return self.settings.default_owner
        return validate_handle(owner, "owner")

    def environment(self, name: str) -> bool:
        return name in self.settings.environment_list

    # ------------------------------------------------------------------ repos
    def get_repo(
        self, conn: psycopg.Connection, owner: str | None, handle: str, *, for_update: bool = False
    ) -> dict[str, Any]:
        owner = self.owner(owner)
        sql = "SELECT * FROM repos WHERE owner = %s AND handle = %s"
        if for_update:
            sql += " FOR UPDATE"
        row = conn.execute(sql, (owner, handle)).fetchone()
        if row is None:
            raise NotFound(f"Repo {owner}/{handle} not found.")
        return row

    def find_repo(self, conn: psycopg.Connection, owner: str | None, handle: str) -> dict[str, Any] | None:
        try:
            return self.get_repo(conn, owner, handle)
        except NotFound:
            return None

    def create_repo(
        self,
        conn: psycopg.Connection,
        *,
        owner: str | None,
        handle: str,
        repo_type: RepoType,
        description: str = "",
        readme: str = "",
        tags: list[str] | None = None,
        is_public: bool = False,
    ) -> dict[str, Any]:
        owner = self.owner(owner)
        validate_handle(handle)
        if repo_type not in ("agent", "skill"):
            raise ValidationFailed(f"repo_type must be 'agent' or 'skill', got {repo_type!r}.")
        row = conn.execute(
            """
            INSERT INTO repos (owner, handle, repo_type, description, readme, tags, is_public)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (owner, handle) DO NOTHING
            RETURNING *
            """,
            (owner, handle, repo_type, description or "", readme or "", list(tags or []), is_public),
        ).fetchone()
        if row is None:
            raise Conflict(f"Repo {owner}/{handle} already exists.")
        return row

    def update_repo(self, conn: psycopg.Connection, repo: dict[str, Any], **fields: Any) -> dict[str, Any]:
        allowed = {"description", "readme", "tags", "is_public", "is_archived"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return repo
        if "tags" in updates:
            updates["tags"] = list(updates["tags"])
        sets = ", ".join(f"{k} = %({k})s" for k in updates)
        return conn.execute(
            f"UPDATE repos SET {sets}, updated_at = now() WHERE id = %(id)s RETURNING *",
            {**updates, "id": repo["id"]},
        ).fetchone()

    def delete_repo(self, conn: psycopg.Connection, repo: dict[str, Any]) -> None:
        conn.execute("DELETE FROM repos WHERE id = %s", (repo["id"],))

    def list_repos(
        self,
        conn: psycopg.Connection,
        *,
        repo_type: str | None = None,
        query: str | None = None,
        is_archived: bool | None = False,
        is_public: bool | None = None,
        owner: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where, params = ["TRUE"], {}
        if repo_type:
            where.append("r.repo_type = %(repo_type)s")
            params["repo_type"] = repo_type
        if is_archived is not None:
            where.append("r.is_archived = %(is_archived)s")
            params["is_archived"] = is_archived
        if is_public is not None:
            where.append("r.is_public = %(is_public)s")
            params["is_public"] = is_public
        if owner:
            where.append("r.owner = %(owner)s")
            params["owner"] = self.owner(owner)
        if query:
            params["q"] = f"%{_escape_like(query)}%"
            where.append(
                "(r.handle ILIKE %(q)s OR r.owner ILIKE %(q)s OR r.description ILIKE %(q)s"
                " OR array_to_string(r.tags, ' ') ILIKE %(q)s)"
            )
        params.update(limit=max(1, min(limit, 500)), offset=max(0, offset))
        rows = conn.execute(
            f"""
            SELECT r.*, count(*) OVER () AS total,
                   c.commit_hash AS head_commit_hash, c.created_at AS head_created_at,
                   c.message AS head_message, c.created_by AS head_created_by
            FROM repos r LEFT JOIN commits c ON c.id = r.head_commit_id
            WHERE {" AND ".join(where)}
            ORDER BY r.updated_at DESC, r.handle
            LIMIT %(limit)s OFFSET %(offset)s
            """,
            params,
        ).fetchall()
        total = rows[0]["total"] if rows else self._count(conn, where, params)
        refs = self.refs_for_repos(conn, [r["id"] for r in rows])
        for r in rows:
            r["refs"] = refs.get(r["id"], [])
        return rows, total

    def _count(self, conn: psycopg.Connection, where: list[str], params: dict[str, Any]) -> int:
        row = conn.execute(f"SELECT count(*) AS n FROM repos r WHERE {' AND '.join(where)}", params).fetchone()
        return row["n"]

    def refs_for_repos(self, conn: psycopg.Connection, repo_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict]]:
        if not repo_ids:
            return {}
        rows = conn.execute(
            """
            SELECT t.repo_id, t.name, t.is_environment, t.updated_at, t.updated_by, c.commit_hash
            FROM tags t JOIN commits c ON c.id = t.commit_id
            WHERE t.repo_id = ANY(%s)
            ORDER BY t.is_environment DESC, t.name
            """,
            (repo_ids,),
        ).fetchall()
        out: dict[uuid.UUID, list[dict]] = {}
        for r in rows:
            out.setdefault(r.pop("repo_id"), []).append(r)
        return out

    def repo_details(self, conn: psycopg.Connection, repo: dict[str, Any]) -> dict[str, Any]:
        """Repo row + head commit summary + refs."""
        out = dict(repo)
        head = self.get_commit_by_id(conn, repo["head_commit_id"]) if repo["head_commit_id"] else None
        out["head_commit_hash"] = head["commit_hash"] if head else None
        out["head_created_at"] = head["created_at"] if head else None
        out["head_message"] = head["message"] if head else None
        out["head_created_by"] = head["created_by"] if head else None
        out["refs"] = self.refs_for_repos(conn, [repo["id"]]).get(repo["id"], [])
        return out

    # ------------------------------------------------------------------ commits
    def get_commit_by_id(self, conn: psycopg.Connection, commit_id: uuid.UUID) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT c.*, p.commit_hash AS parent_hash
            FROM commits c LEFT JOIN commits p ON p.id = c.parent_id
            WHERE c.id = %s
            """,
            (commit_id,),
        ).fetchone()
        if row is None:
            raise NotFound(f"Commit {commit_id} not found.")
        return row

    def head_commit(self, conn: psycopg.Connection, repo: dict[str, Any]) -> dict[str, Any] | None:
        return self.get_commit_by_id(conn, repo["head_commit_id"]) if repo["head_commit_id"] else None

    def find_commit_by_hash(
        self, conn: psycopg.Connection, repo: dict[str, Any], ref: str
    ) -> dict[str, Any] | None:
        ref = ref.lower()
        if not HEX_RE.match(ref):
            return None
        rows = conn.execute(
            """
            SELECT c.*, p.commit_hash AS parent_hash
            FROM commits c LEFT JOIN commits p ON p.id = c.parent_id
            WHERE c.repo_id = %s AND c.commit_hash LIKE %s
            LIMIT 2
            """,
            (repo["id"], ref + "%"),
        ).fetchall()
        if len(rows) > 1:
            raise ValidationFailed(f"Commit prefix {ref!r} is ambiguous; use more characters.")
        return rows[0] if rows else None

    def resolve_version(
        self, conn: psycopg.Connection, repo: dict[str, Any], version: str | None
    ) -> dict[str, Any]:
        """Resolve ``latest`` / tag / commit-hash prefix / commit UUID to a commit row."""
        full_name = f"{repo['owner']}/{repo['handle']}"
        if version in (None, "", "latest"):
            head = self.head_commit(conn, repo)
            if head is None:
                raise NotFound(f"Repo {full_name} has no commits yet.")
            return head
        tag = conn.execute(
            "SELECT commit_id FROM tags WHERE repo_id = %s AND name = %s", (repo["id"], version)
        ).fetchone()
        if tag:
            return self.get_commit_by_id(conn, tag["commit_id"])
        commit = self.find_commit_by_hash(conn, repo, version)
        if commit:
            return commit
        try:
            commit_uuid = uuid.UUID(version)
        except ValueError:
            commit_uuid = None
        if commit_uuid:
            row = conn.execute(
                "SELECT id FROM commits WHERE repo_id = %s AND id = %s", (repo["id"], commit_uuid)
            ).fetchone()
            if row:
                return self.get_commit_by_id(conn, row["id"])
        raise NotFound(f"Version {version!r} not found in {full_name} (not a tag or commit).")

    def load_tree(self, conn: psycopg.Connection, commit_id: uuid.UUID | None) -> dict[str, Entry]:
        if commit_id is None:
            return {}
        rows = conn.execute(
            """
            SELECT path, entry_type, blob_sha256, link_owner, link_handle, link_commit_hash
            FROM tree_entries WHERE commit_id = %s
            """,
            (commit_id,),
        ).fetchall()
        return {
            r["path"]: Entry(
                type=r["entry_type"],
                blob_sha256=r["blob_sha256"],
                owner=r["link_owner"],
                repo_handle=r["link_handle"],
                commit_hash=r["link_commit_hash"],
            )
            for r in rows
        }

    def load_contents(self, conn: psycopg.Connection, entries: list[Entry]) -> None:
        """Fill ``content`` for file entries in place (one query)."""
        missing = {e.blob_sha256 for e in entries if e.type == "file" and e.content is None}
        if not missing:
            return
        rows = conn.execute(
            "SELECT sha256, content FROM blobs WHERE sha256 = ANY(%s)", (list(missing),)
        ).fetchall()
        by_sha = {r["sha256"]: r["content"] for r in rows}
        for e in entries:
            if e.type == "file" and e.content is None:
                e.content = by_sha.get(e.blob_sha256)

    def blob_sizes(self, conn: psycopg.Connection, shas: list[str]) -> dict[str, int]:
        if not shas:
            return {}
        rows = conn.execute(
            "SELECT sha256, size_bytes FROM blobs WHERE sha256 = ANY(%s)", (shas,)
        ).fetchall()
        return {r["sha256"]: r["size_bytes"] for r in rows}

    def tags_by_commit(self, conn: psycopg.Connection, repo: dict[str, Any]) -> dict[uuid.UUID, list[str]]:
        rows = conn.execute(
            "SELECT commit_id, name FROM tags WHERE repo_id = %s ORDER BY is_environment DESC, name",
            (repo["id"],),
        ).fetchall()
        out: dict[uuid.UUID, list[str]] = {}
        for r in rows:
            out.setdefault(r["commit_id"], []).append(r["name"])
        return out

    def list_commits(
        self, conn: psycopg.Connection, repo: dict[str, Any], *, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        rows = conn.execute(
            """
            SELECT c.*, p.commit_hash AS parent_hash
            FROM commits c LEFT JOIN commits p ON p.id = c.parent_id
            WHERE c.repo_id = %s
            ORDER BY c.seq DESC
            LIMIT %s OFFSET %s
            """,
            (repo["id"], max(1, min(limit, 500)), max(0, offset)),
        ).fetchall()
        tags = self.tags_by_commit(conn, repo)
        for r in rows:
            r["tags"] = tags.get(r["id"], [])
        return rows, repo["num_commits"]

    # ------------------------------------------------------------------ links
    def _validate_link(self, conn: psycopg.Connection, repo: dict[str, Any], entry: Entry) -> Entry:
        owner = self.owner(entry.owner) if entry.owner not in (None, "", "-") else repo["owner"]
        handle = validate_handle(entry.repo_handle or "", "linked repo_handle")
        if owner == repo["owner"] and handle == repo["handle"]:
            raise ValidationFailed("A repo can't link to itself.")
        target = self.find_repo(conn, owner, handle)
        if target is None:
            raise ValidationFailed(f"Linked repo {owner}/{handle} does not exist.")
        if target["repo_type"] != entry.type:
            raise ValidationFailed(
                f"Linked repo {owner}/{handle} is a {target['repo_type']}, but the entry type is {entry.type!r}."
            )
        pinned = None
        if entry.commit_hash:
            commit = self.resolve_version(conn, target, entry.commit_hash)
            pinned = commit["commit_hash"]
        return Entry(type=entry.type, owner=owner, repo_handle=handle, commit_hash=pinned)

    def resolve_link(self, conn: psycopg.Connection, entry: Entry) -> dict[str, Any]:
        """Describe where a link entry points *right now* (unpinned → target HEAD)."""
        info: dict[str, Any] = {
            "type": entry.type,
            "owner": entry.owner,
            "repo_handle": entry.repo_handle,
            "pinned": entry.commit_hash is not None,
            "commit_hash": entry.commit_hash,
            "commit_id": None,
            "error": None,
        }
        target = self.find_repo(conn, entry.owner, entry.repo_handle or "")
        if target is None:
            info["error"] = f"Linked repo {entry.owner}/{entry.repo_handle} not found."
            return info
        try:
            commit = self.resolve_version(conn, target, entry.commit_hash)
        except NotFound as exc:
            info["error"] = exc.message
            return info
        info["commit_hash"] = commit["commit_hash"]
        info["commit_id"] = commit["id"]
        info["repo"] = target
        info["commit"] = commit
        return info

    # ------------------------------------------------------------------ create commit
    def create_commit(
        self,
        conn: psycopg.Connection,
        repo: dict[str, Any],
        patch: dict[str, Entry | None],
        *,
        parent_commit: str | None = None,
        message: str = "",
        actor: str = "anonymous",
        rebase: bool = False,
    ) -> CommitResult:
        """Apply ``patch`` (path → entry, ``None`` deletes) on top of HEAD and commit.

        * ``parent_commit`` enables optimistic concurrency: if HEAD moved since
          that commit the call fails with 409, unless ``rebase`` is set and no
          commit since then touched any path in the patch.
        """
        repo = self.get_repo(conn, repo["owner"], repo["handle"], for_update=True)  # serialise writers
        message = (message or "").strip()[:1000]
        head = self.head_commit(conn, repo)
        head_tree = self.load_tree(conn, head["id"] if head else None)

        normalized: dict[str, Entry | None] = {}
        for raw_path, entry in patch.items():
            path = normalize_path(raw_path)
            if path in normalized:
                raise ValidationFailed(f"Path {path!r} appears twice in the commit.")
            normalized[path] = entry

        rebased = False
        if parent_commit:
            parent = self.find_commit_by_hash(conn, repo, parent_commit)
            if parent is None:
                raise Conflict(
                    f"Parent commit {parent_commit!r} not found in {repo['owner']}/{repo['handle']}.",
                    head_commit_hash=head["commit_hash"] if head else None,
                )
            if head is None or parent["id"] != head["id"]:
                if not rebase:
                    raise Conflict(
                        "Parent commit is not the latest commit; pull and retry (or pass rebase=true).",
                        head_commit_hash=head["commit_hash"] if head else None,
                    )
                changed_since = _changed_paths(self.load_tree(conn, parent["id"]), head_tree)
                touched = set(normalized)
                conflicts = sorted(
                    p
                    for p in changed_since
                    if p in touched or any(p.startswith(t + "/") or t.startswith(p + "/") for t in touched)
                )
                if conflicts:
                    raise Conflict(
                        "Paths changed since the parent commit: " + ", ".join(conflicts),
                        head_commit_hash=head["commit_hash"],
                        conflicting_paths=conflicts,
                    )
                rebased = True

        new_tree = dict(head_tree)
        new_blobs: dict[str, str] = {}
        for path, entry in normalized.items():
            if entry is None:
                if path in new_tree:
                    del new_tree[path]
                else:  # deleting a folder removes everything under it
                    for p in [p for p in new_tree if p.startswith(path + "/")]:
                        del new_tree[p]
                continue
            if entry.type == "file":
                if entry.content is None and entry.blob_sha256 is None:
                    raise ValidationFailed(f"File entry {path!r} has no content.")
                if entry.content is not None:
                    size = len(entry.content.encode("utf-8"))
                    if size > self.settings.max_file_bytes:
                        raise ValidationFailed(
                            f"File {path!r} is {size} bytes; the limit is {self.settings.max_file_bytes}."
                        )
                    sha = sha256_text(entry.content)
                    new_blobs[sha] = entry.content
                    entry = Entry(type="file", content=entry.content, blob_sha256=sha)
                new_tree[path] = entry
            elif entry.type in ("agent", "skill"):
                new_tree[path] = self._validate_link(conn, repo, entry)
            else:
                raise ValidationFailed(f"Unknown entry type {entry.type!r} for {path!r}.")

        if len(new_tree) > self.settings.max_tree_entries:
            raise ValidationFailed(f"A commit may contain at most {self.settings.max_tree_entries} entries.")
        check_nesting(set(new_tree))

        files_changed = _files_changed(head_tree, new_tree)
        if head is not None and not files_changed:
            head["tags"] = self.tags_by_commit(conn, repo).get(head["id"], [])
            return CommitResult(commit=head, created=False, rebased=False)
        if head is None and not new_tree:
            raise ValidationFailed("The first commit must contain at least one file.")

        if new_blobs:
            conn.cursor().executemany(
                "INSERT INTO blobs (sha256, content, size_bytes) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                [(sha, text, len(text.encode("utf-8"))) for sha, text in new_blobs.items()],
            )

        created_at = datetime.now(UTC)
        parent_hash = head["commit_hash"] if head else None
        commit_hash = compute_commit_hash(parent_hash, new_tree, message, actor, created_at)
        commit = conn.execute(
            """
            INSERT INTO commits (repo_id, commit_hash, parent_id, seq, message, created_by, created_at, files_changed)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                repo["id"],
                commit_hash,
                head["id"] if head else None,
                repo["num_commits"] + 1,
                message,
                actor,
                created_at,
                Jsonb(files_changed),
            ),
        ).fetchone()
        conn.cursor().executemany(
            """
            INSERT INTO tree_entries
                (commit_id, path, entry_type, blob_sha256, link_owner, link_handle, link_commit_hash)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (commit["id"], path, e.type, e.blob_sha256, e.owner, e.repo_handle, e.commit_hash)
                for path, e in new_tree.items()
            ],
        )
        conn.execute(
            "UPDATE repos SET head_commit_id = %s, num_commits = num_commits + 1, updated_at = now() WHERE id = %s",
            (commit["id"], repo["id"]),
        )
        commit["parent_hash"] = parent_hash
        commit["tags"] = []
        webhooks.enqueue_commit_event(
            conn,
            repo=repo,
            commit=commit,
            parent_hash=parent_hash,
            files_changed=files_changed,
            url=self.commit_url(repo, commit_hash),
        )
        return CommitResult(commit=commit, created=True, rebased=rebased, files_changed=files_changed)

    def commit_url(self, repo: dict[str, Any], commit_hash: str) -> str:
        base = self.settings.public_url.rstrip("/")
        return f"{base}/hub/{repo['owner']}/{repo['handle']}?commit={commit_hash[:8]}"

    # ------------------------------------------------------------------ read helpers
    def directory(
        self, conn: psycopg.Connection, repo: dict[str, Any], version: str | None, *, prefix: str | None = None
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """Return (commit, files) where files maps path → serialisable entry (links resolved)."""
        commit = self.resolve_version(conn, repo, version)
        tree = self.load_tree(conn, commit["id"])
        if prefix:
            prefix = normalize_path(prefix)
            tree = {p: e for p, e in tree.items() if p == prefix or p.startswith(prefix + "/")}
        self.load_contents(conn, list(tree.values()))
        files: dict[str, dict[str, Any]] = {}
        for path, e in sorted(tree.items()):
            if e.type == "file":
                files[path] = {"type": "file", "content": e.content}
            else:
                info = self.resolve_link(conn, e)
                files[path] = {k: v for k, v in info.items() if k not in ("repo", "commit")}
        return commit, files

    def flatten(
        self,
        conn: psycopg.Connection,
        repo: dict[str, Any],
        version: str | None,
        *,
        prefix: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, str], dict[str, dict[str, Any]]]:
        """Materialise a commit: linked repos' files are inlined under the link path."""
        commit = self.resolve_version(conn, repo, version)
        prefix = normalize_path(prefix) if prefix else None
        files: dict[str, str] = {}
        links: dict[str, dict[str, Any]] = {}
        self._flatten_into(conn, commit, "", files, links, depth=0, seen={repo["id"]}, prefix=prefix)
        return commit, files, links

    def _flatten_into(
        self,
        conn: psycopg.Connection,
        commit: dict[str, Any],
        mount: str,
        files: dict[str, str],
        links: dict[str, dict[str, Any]],
        *,
        depth: int,
        seen: set[uuid.UUID],
        prefix: str | None,
    ) -> None:
        tree = self.load_tree(conn, commit["id"])

        def wanted(full: str, is_link: bool) -> bool:
            if prefix is None:
                return True
            if full == prefix or full.startswith(prefix + "/"):
                return True
            return is_link and prefix.startswith(full + "/")

        selected = {p: e for p, e in tree.items() if wanted(mount + p, e.type != "file")}
        self.load_contents(conn, [e for e in selected.values() if e.type == "file"])
        for path, e in sorted(selected.items()):
            full = mount + path
            if e.type == "file":
                files[full] = e.content or ""
                continue
            info = self.resolve_link(conn, e)
            target_repo, target_commit = info.pop("repo", None), info.pop("commit", None)
            if info["error"] is None and target_repo is not None:
                if target_repo["id"] in seen:
                    info["error"] = "Link cycle detected; not expanded."
                elif depth + 1 > self.settings.max_link_depth:
                    info["error"] = f"Link depth limit ({self.settings.max_link_depth}) reached; not expanded."
            info["repo_type"] = target_repo["repo_type"] if target_repo else None
            links[full] = info
            if info["error"] is None and target_repo is not None:
                self._flatten_into(
                    conn,
                    target_commit,
                    full + "/",
                    files,
                    links,
                    depth=depth + 1,
                    seen=seen | {target_repo["id"]},
                    prefix=prefix,
                )

    def tree_listing(self, conn: psycopg.Connection, commit: dict[str, Any]) -> list[dict[str, Any]]:
        tree = self.load_tree(conn, commit["id"])
        sizes = self.blob_sizes(conn, [e.blob_sha256 for e in tree.values() if e.blob_sha256])
        out = []
        for path, e in sorted(tree.items()):
            item: dict[str, Any] = {"path": path, "type": e.type}
            if e.type == "file":
                item.update(sha256=e.blob_sha256, size=sizes.get(e.blob_sha256, 0))
            else:
                info = self.resolve_link(conn, e)
                item.update({k: v for k, v in info.items() if k not in ("repo", "commit")})
            out.append(item)
        return out

    def read_file(
        self, conn: psycopg.Connection, repo: dict[str, Any], version: str | None, path: str
    ) -> tuple[dict[str, Any], str]:
        commit = self.resolve_version(conn, repo, version)
        path = normalize_path(path)
        entry = self.load_tree(conn, commit["id"]).get(path)
        if entry is None or entry.type != "file":
            raise NotFound(f"File {path!r} not found at {commit['commit_hash'][:8]}.")
        self.load_contents(conn, [entry])
        return commit, entry.content or ""

    # ------------------------------------------------------------------ diff & restore
    def diff(
        self, conn: psycopg.Connection, repo: dict[str, Any], from_ref: str | None, to_ref: str | None
    ) -> tuple[dict[str, Any] | None, dict[str, Any], list[dict[str, Any]]]:
        to_commit = self.resolve_version(conn, repo, to_ref)
        if from_ref:
            from_commit = self.resolve_version(conn, repo, from_ref)
        elif to_commit["parent_id"]:
            from_commit = self.get_commit_by_id(conn, to_commit["parent_id"])
        else:
            from_commit = None
        old = self.load_tree(conn, from_commit["id"] if from_commit else None)
        new = self.load_tree(conn, to_commit["id"])
        self.load_contents(conn, [*old.values(), *new.values()])
        changes = []
        for path in sorted(set(old) | set(new)):
            o, n = old.get(path), new.get(path)
            if o is not None and n is not None and o.key() == n.key():
                continue
            action = "added" if o is None else "removed" if n is None else "modified"
            changes.append(
                {"path": path, "action": action, "old": _entry_json(o), "new": _entry_json(n)}
            )
        return from_commit, to_commit, changes

    def restore(
        self,
        conn: psycopg.Connection,
        repo: dict[str, Any],
        version: str,
        *,
        keep_prefixes: list[str] | None = None,
        actor: str = "anonymous",
        message: str | None = None,
    ) -> CommitResult:
        """Create a new HEAD commit whose tree equals ``version``'s tree.

        Paths under ``keep_prefixes`` keep their current (HEAD) state, e.g. keep
        ``memories/`` so rolling back instructions doesn't erase learned memory.
        """
        target = self.resolve_version(conn, repo, version)
        head = self.head_commit(conn, repo)
        head_tree = self.load_tree(conn, head["id"] if head else None)
        target_tree = self.load_tree(conn, target["id"])
        keep = [normalize_path(p).rstrip("/") for p in (keep_prefixes or [])]

        def kept(path: str) -> bool:
            return any(path == k or path.startswith(k + "/") for k in keep)

        desired = {p: e for p, e in target_tree.items() if not kept(p)}
        desired.update({p: e for p, e in head_tree.items() if kept(p)})
        patch: dict[str, Entry | None] = {p: None for p in head_tree if p not in desired}
        patch.update({p: e for p, e in desired.items() if p not in head_tree or head_tree[p].key() != e.key()})
        return self.create_commit(
            conn,
            repo,
            patch,
            parent_commit=head["commit_hash"] if head else None,
            message=message or f"Restore {target['commit_hash'][:8]}",
            actor=actor,
        )

    # ------------------------------------------------------------------ tags
    def list_tags(self, conn: psycopg.Connection, repo: dict[str, Any]) -> list[dict[str, Any]]:
        return self.refs_for_repos(conn, [repo["id"]]).get(repo["id"], [])

    def set_tag(
        self, conn: psycopg.Connection, repo: dict[str, Any], name: str, version: str | None, actor: str
    ) -> dict[str, Any]:
        validate_tag(name)
        commit = self.resolve_version(conn, repo, version)
        prev = conn.execute(
            "SELECT commit_id FROM tags WHERE repo_id = %s AND name = %s FOR UPDATE", (repo["id"], name)
        ).fetchone()
        conn.execute(
            """
            INSERT INTO tags (repo_id, name, commit_id, is_environment, updated_by, updated_at)
            VALUES (%s, %s, %s, %s, %s, now())
            ON CONFLICT (repo_id, name) DO UPDATE
              SET commit_id = EXCLUDED.commit_id, updated_by = EXCLUDED.updated_by, updated_at = now()
            """,
            (repo["id"], name, commit["id"], self.environment(name), actor),
        )
        if prev is None or prev["commit_id"] != commit["id"]:
            conn.execute(
                "INSERT INTO tag_events (repo_id, name, from_commit_id, to_commit_id, actor) VALUES (%s, %s, %s, %s, %s)",
                (repo["id"], name, prev["commit_id"] if prev else None, commit["id"], actor),
            )
        conn.execute("UPDATE repos SET updated_at = now() WHERE id = %s", (repo["id"],))
        return {
            "name": name,
            "commit_hash": commit["commit_hash"],
            "is_environment": self.environment(name),
            "updated_by": actor,
        }

    def delete_tag(self, conn: psycopg.Connection, repo: dict[str, Any], name: str, actor: str) -> None:
        prev = conn.execute(
            "DELETE FROM tags WHERE repo_id = %s AND name = %s RETURNING commit_id", (repo["id"], name)
        ).fetchone()
        if prev is None:
            raise NotFound(f"Tag {name!r} not found.")
        conn.execute(
            "INSERT INTO tag_events (repo_id, name, from_commit_id, to_commit_id, actor) VALUES (%s, %s, %s, NULL, %s)",
            (repo["id"], name, prev["commit_id"], actor),
        )

    def tag_events(self, conn: psycopg.Connection, repo: dict[str, Any], limit: int = 100) -> list[dict[str, Any]]:
        return conn.execute(
            """
            SELECT e.id, e.name, e.actor, e.created_at,
                   f.commit_hash AS from_commit_hash, t.commit_hash AS to_commit_hash
            FROM tag_events e
            LEFT JOIN commits f ON f.id = e.from_commit_id
            LEFT JOIN commits t ON t.id = e.to_commit_id
            WHERE e.repo_id = %s ORDER BY e.id DESC LIMIT %s
            """,
            (repo["id"], limit),
        ).fetchall()

    # ------------------------------------------------------------------ discovery
    def dependents(self, conn: psycopg.Connection, repo: dict[str, Any]) -> list[dict[str, Any]]:
        return conn.execute(
            """
            SELECT r.owner, r.handle, r.repo_type, te.path, te.link_commit_hash AS pinned_commit_hash
            FROM tree_entries te JOIN repos r ON r.head_commit_id = te.commit_id
            WHERE te.entry_type <> 'file' AND te.link_owner = %s AND te.link_handle = %s
            ORDER BY r.owner, r.handle, te.path
            """,
            (repo["owner"], repo["handle"]),
        ).fetchall()

    def search(self, conn: psycopg.Connection, query: str, limit: int = 50) -> list[dict[str, Any]]:
        like = f"%{_escape_like(query)}%"
        rows = conn.execute(
            """
            SELECT r.owner, r.handle, r.repo_type, te.path, b.content
            FROM repos r
            JOIN tree_entries te ON te.commit_id = r.head_commit_id
            JOIN blobs b ON b.sha256 = te.blob_sha256
            WHERE NOT r.is_archived AND (b.content ILIKE %s OR te.path ILIKE %s)
            ORDER BY r.updated_at DESC, te.path
            LIMIT %s
            """,
            (like, like, max(1, min(limit, 200))),
        ).fetchall()
        needle = query.lower()
        results = []
        for r in rows:
            matches = []
            for no, line in enumerate(r.pop("content").splitlines(), start=1):
                if needle in line.lower():
                    matches.append({"line": no, "text": line[:300]})
                    if len(matches) >= 3:
                        break
            results.append({**r, "matches": matches})
        return results


# --------------------------------------------------------------------------- helpers
def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _changed_paths(old: dict[str, Entry], new: dict[str, Entry]) -> set[str]:
    return {p for p in set(old) | set(new) if (old.get(p) is None) != (new.get(p) is None)
            or (old.get(p) is not None and old[p].key() != new[p].key())}


def _files_changed(old: dict[str, Entry], new: dict[str, Entry]) -> list[dict[str, str]]:
    out = []
    for p in sorted(set(old) | set(new)):
        if p not in old:
            out.append({"path": p, "action": "added"})
        elif p not in new:
            out.append({"path": p, "action": "removed"})
        elif old[p].key() != new[p].key():
            out.append({"path": p, "action": "modified"})
    return out


def _entry_json(e: Entry | None) -> dict[str, Any] | None:
    if e is None:
        return None
    if e.type == "file":
        return {"type": "file", "content": e.content, "sha256": e.blob_sha256}
    return {"type": e.type, "owner": e.owner, "repo_handle": e.repo_handle, "commit_hash": e.commit_hash}
