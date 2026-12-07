"""``ctxhub`` command-line interface.

Examples::

    ctxhub ls --type agent
    ctxhub pull default/assistant:production ./assistant
    ctxhub push ./assistant default/assistant -m "Tighten tone"
    ctxhub log assistant
    ctxhub diff assistant production latest
    ctxhub promote assistant production 3fa9c2e1
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from .client import Client
from .errors import ConflictError, CtxhubError
from .identifiers import parse_identifier
from .schemas import FileEntry

MARKER = ".ctxhub.json"


# --------------------------------------------------------------------------- helpers
def _print_table(rows: list[list[str]], headers: list[str]) -> None:
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows, strict=False)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*[str(x) for x in row]))


def _read_marker(directory: Path) -> dict[str, Any] | None:
    marker = directory / MARKER
    if marker.exists():
        return json.loads(marker.read_text(encoding="utf-8"))
    return None


def _write_marker(directory: Path, data: dict[str, Any]) -> None:
    (directory / MARKER).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _under(path: str, mounts: list[str]) -> bool:
    return any(path == m or path.startswith(m + "/") for m in mounts)


def _local_files(directory: Path, link_mounts: list[str]) -> dict[str, str]:
    files: dict[str, str] = {}
    for p in sorted(directory.rglob("*")):
        rel = p.relative_to(directory).as_posix()
        if not p.is_file() or any(part.startswith(".") for part in rel.split("/")):
            continue
        if _under(rel, link_mounts):
            continue  # materialised from a linked repo; not ours to push
        try:
            files[rel] = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            print(f"warning: skipping non-UTF-8 file {rel}", file=sys.stderr)
    return files


# --------------------------------------------------------------------------- commands
def cmd_ls(c: Client, a: argparse.Namespace) -> None:
    result = c.list_repos(a.type, query=a.query, limit=a.limit)
    rows = []
    for r in result.repos:
        envs = " ".join(f"{ref.name}@{ref.commit_hash[:8]}" for ref in r.refs if ref.is_environment)
        rows.append([r.full_name, r.repo_type, r.head.short_hash if r.head else "-", str(r.num_commits), envs or "-",
                     (r.description or "")[:50]])
    _print_table(rows, ["REPO", "TYPE", "HEAD", "COMMITS", "ENVIRONMENTS", "DESCRIPTION"])
    print(f"\n{len(rows)} of {result.total}")


def cmd_log(c: Client, a: argparse.Namespace) -> None:
    for commit in c.list_commits(a.identifier, limit=a.n):
        tags = f" ({', '.join(commit.tags)})" if commit.tags else ""
        print(f"{commit.short_hash}{tags}  {commit.created_at:%Y-%m-%d %H:%M}  {commit.created_by}")
        print(f"    {commit.message or '(no message)'}")
        for ch in commit.files_changed:
            print(f"    {ch.action[0].upper()} {ch.path}")


def cmd_cat(c: Client, a: argparse.Namespace) -> None:
    sys.stdout.write(c.read_file(a.identifier, a.path, version=a.version))


def cmd_pull(c: Client, a: argparse.Namespace) -> None:
    ident = parse_identifier(a.identifier)
    version = a.version or ident.version
    directory = Path(a.directory or ident.name)
    marker = _read_marker(directory) if directory.exists() else None
    if directory.exists() and any(directory.iterdir()) and marker is None and not a.force:
        raise CtxhubError(f"{directory} is not empty and has no {MARKER}; use --force to overwrite.")
    flat = c.pull(ident.path, version=version)
    # Remove files from the previous pull, then write the new snapshot.
    if marker:
        for rel in marker.get("files", []):
            (directory / rel).unlink(missing_ok=True)
        for mount in marker.get("links", {}):
            shutil.rmtree(directory / mount, ignore_errors=True)
    directory.mkdir(parents=True, exist_ok=True)
    own = [p for p in flat.files if not _under(p, list(flat.links))]
    for rel, content in flat.files.items():
        target = directory / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _write_marker(
        directory,
        {
            "identifier": f"{flat.owner}/{flat.repo_handle}",
            "repo_type": flat.repo_type,
            "version": version or "latest",
            "commit_hash": flat.commit_hash,
            "files": own,
            "links": {p: link.model_dump(exclude_none=True) for p, link in flat.links.items()},
            "server": c.api_url,
        },
    )
    print(f"Pulled {flat.owner}/{flat.repo_handle}@{flat.commit_hash[:8]} → {directory} "
          f"({len(own)} files, {len(flat.links)} linked repos)")


def cmd_push(c: Client, a: argparse.Namespace) -> None:
    directory = Path(a.directory)
    if not directory.is_dir():
        raise CtxhubError(f"{directory} is not a directory.")
    marker = _read_marker(directory) or {}
    identifier = a.identifier or marker.get("identifier")
    if not identifier:
        raise CtxhubError("No identifier given and no .ctxhub.json marker found.")
    ident = parse_identifier(identifier)
    link_mounts = list(marker.get("links", {}))
    local = _local_files(directory, link_mounts)

    repo_type = a.type or marker.get("repo_type")
    if repo_type is None:
        repo_type = "skill" if "SKILL.md" in local and "AGENTS.md" not in local else "agent"

    if not c.repo_exists(ident.path):
        c.create_repo(ident.path, repo_type, description=a.description or "")
        base_files: dict[str, str] = {}
        parent = None
    else:
        parent = marker.get("commit_hash") if marker.get("identifier") else None
        base = c.pull_agent(ident.path, version=parent) if parent else c.pull_agent(ident.path)
        parent = parent or base.commit_hash
        base_files = {p: e.content for p, e in base.files.items() if isinstance(e, FileEntry)}
        link_mounts += [p for p, e in base.files.items() if not isinstance(e, FileEntry)]

    patch: dict[str, FileEntry | None] = {}
    for rel, content in local.items():
        if base_files.get(rel) != content:
            patch[rel] = FileEntry(content=content)
    for rel in base_files:
        if rel not in local and not _under(rel, link_mounts):
            patch[rel] = None
    if not patch:
        print("Nothing to push; already up to date.")
        return
    for rel, entry in sorted(patch.items()):
        print(f"  {'D' if entry is None else ('A' if rel not in base_files else 'M')} {rel}")
    try:
        result = c.commit(ident.path, patch, parent_commit=parent, message=a.message or "", rebase=a.rebase)
    except ConflictError as exc:
        raise CtxhubError(
            f"{exc} Remote head is {(exc.head_commit_hash or '')[:8]}; pull first or retry with --rebase."
        ) from exc
    marker.update(
        identifier=c.get_repo(ident.path).full_name,
        repo_type=repo_type,
        commit_hash=result.commit.commit_hash,
        files=sorted(local),
        server=c.api_url,
    )
    marker.setdefault("links", {})
    _write_marker(directory, marker)
    print(f"Pushed {ident.name}@{result.commit.short_hash}" + (" (rebased)" if result.rebased else ""))
    if result.url:
        print(result.url)


def cmd_diff(c: Client, a: argparse.Namespace) -> None:
    d = c.diff(a.identifier, from_=a.from_ref, to=a.to_ref)
    print(f"diff {d.from_.short_hash if d.from_ else '(empty)'}..{d.to.short_hash}")
    for ch in d.changes:
        old = (ch.old or {}).get("content") if (ch.old or {}).get("type") == "file" else json.dumps(ch.old)
        new = (ch.new or {}).get("content") if (ch.new or {}).get("type") == "file" else json.dumps(ch.new)
        lines = difflib.unified_diff(
            (old or "").splitlines(keepends=True) if ch.old else [],
            (new or "").splitlines(keepends=True) if ch.new else [],
            fromfile=f"a/{ch.path}" if ch.old else "/dev/null",
            tofile=f"b/{ch.path}" if ch.new else "/dev/null",
        )
        sys.stdout.writelines(line if line.endswith("\n") else line + "\n" for line in lines)


def cmd_tag(c: Client, a: argparse.Namespace) -> None:
    if a.delete:
        c.delete_tag(a.identifier, a.name)
        print(f"Deleted tag {a.name}")
        return
    ref = c.set_tag(a.identifier, a.name, a.commit)
    print(f"{ref.name} → {ref.commit_hash[:8]}")


def cmd_promote(c: Client, a: argparse.Namespace) -> None:
    ref = c.promote(a.identifier, a.environment, a.commit)
    print(f"Promoted {ref.commit_hash[:8]} to {ref.name}")


def cmd_restore(c: Client, a: argparse.Namespace) -> None:
    keep = [] if a.all else (a.keep or None)
    result = c.restore(a.identifier, a.commit, keep_prefixes=keep)
    print(f"Restored {a.commit} as {result.commit.short_hash}" if result.created else "Already identical; nothing to do.")


def cmd_search(c: Client, a: argparse.Namespace) -> None:
    for r in c.search(a.query):
        print(f"{r['owner']}/{r['handle']}:{r['path']}")
        for m in r["matches"]:
            print(f"  {m['line']:>4}: {m['text']}")


# --------------------------------------------------------------------------- entry point
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ctxhub", description="Command-line client for ctxhub.")
    p.add_argument("--url", default=os.environ.get("CTXHUB_API_URL"), help="Server URL (env CTXHUB_API_URL)")
    p.add_argument("--api-key", default=os.environ.get("CTXHUB_API_KEY"), help="API key (env CTXHUB_API_KEY)")
    p.add_argument("--actor", default=os.environ.get("CTXHUB_ACTOR"), help="Commit author name")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("ls", help="List agents and skills")
    s.add_argument("--type", choices=["agent", "skill"])
    s.add_argument("-q", "--query")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(func=cmd_ls)

    s = sub.add_parser("log", help="Show commit history")
    s.add_argument("identifier")
    s.add_argument("-n", type=int, default=20)
    s.set_defaults(func=cmd_log)

    s = sub.add_parser("cat", help="Print a file")
    s.add_argument("identifier")
    s.add_argument("path")
    s.add_argument("--version")
    s.set_defaults(func=cmd_cat)

    s = sub.add_parser("pull", help="Pull a context (with linked skills) into a directory")
    s.add_argument("identifier", help="owner/name[:version]")
    s.add_argument("directory", nargs="?")
    s.add_argument("--version")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_pull)

    s = sub.add_parser("push", help="Commit a directory's changes")
    s.add_argument("directory")
    s.add_argument("identifier", nargs="?")
    s.add_argument("--type", choices=["agent", "skill"])
    s.add_argument("-m", "--message")
    s.add_argument("--description")
    s.add_argument("--rebase", action="store_true", help="Rebase onto remote changes to other paths")
    s.set_defaults(func=cmd_push)

    s = sub.add_parser("diff", help="Show changes between versions")
    s.add_argument("identifier")
    s.add_argument("from_ref", nargs="?")
    s.add_argument("to_ref", nargs="?")
    s.set_defaults(func=cmd_diff)

    s = sub.add_parser("tag", help="Set (or --delete) a tag")
    s.add_argument("identifier")
    s.add_argument("name")
    s.add_argument("commit", nargs="?")
    s.add_argument("--delete", action="store_true")
    s.set_defaults(func=cmd_tag)

    s = sub.add_parser("promote", help="Promote a commit to an environment")
    s.add_argument("identifier")
    s.add_argument("environment", choices=None)
    s.add_argument("commit", nargs="?")
    s.set_defaults(func=cmd_promote)

    s = sub.add_parser("restore", help="Restore a past commit as the latest")
    s.add_argument("identifier")
    s.add_argument("commit")
    s.add_argument("--keep", action="append", help="Keep current state of this path prefix (repeatable)")
    s.add_argument("--all", action="store_true", help="Restore everything (don't keep memories/)")
    s.set_defaults(func=cmd_restore)

    s = sub.add_parser("search", help="Search file contents")
    s.add_argument("query")
    s.set_defaults(func=cmd_search)
    return p


def main(argv: list[str] | None = None, *, client: Client | None = None) -> int:
    args = build_parser().parse_args(argv)
    c = client or Client(args.url, args.api_key, actor=args.actor)
    try:
        args.func(c, args)
    except CtxhubError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if client is None:
            c.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
