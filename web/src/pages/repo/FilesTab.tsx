import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, hub } from "../../api/hub";
import type { Commit, DiffChange, LinkInfo, Repo, TreeItem } from "../../api/types";
import { DiffView } from "../../components/DiffView";
import { LazyEditor as Editor } from "../../components/LazyEditor";
import { FileTree } from "../../components/FileTree";
import { FilePreview } from "../../components/Markdown";
import { Empty, ErrorBox, Spinner, useToast } from "../../components/ui";
import { cx, formatBytes, hubLink, short } from "../../util";
import { AddLinkModal, NewFileModal } from "./modals";

interface Props {
  repo: Repo;
  commit: Commit;
  entries: TreeItem[];
  isHead: boolean;
  path: string | null;
  setPath: (p: string | null) => void;
  onCommitted: () => void;
}

const DEFAULT_FILES = ["AGENTS.md", "SKILL.md", "README.md"];

export function FilesTab({ repo, commit, entries, isHead, path, setPath, onCommitted }: Props) {
  const [modal, setModal] = useState<"file" | "link" | null>(null);
  const selected = path ?? null;
  const entry = selected ? entries.find((e) => e.path === selected) : undefined;
  const fallback = DEFAULT_FILES.find((f) => entries.some((e) => e.path === f));

  return (
    <div className="files-layout">
      <aside className="files-side card">
        <div className="files-side-head">
          <span className="muted small">{entries.length} entries</span>
          <span className="spacer" />
          {isHead && (
            <>
              <button className="btn btn-sm" onClick={() => setModal("file")}>
                + File
              </button>
              <button className="btn btn-sm" onClick={() => setModal("link")} title="Link a skill or sub-agent">
                + Link
              </button>
            </>
          )}
        </div>
        <button className={cx("tree-row", "tree-changes", selected === null && "tree-selected")} onClick={() => setPath(null)}>
          <span className="tree-icon">±</span> Changes in <code>{commit.short_hash}</code>
        </button>
        <FileTree entries={entries} selected={selected} onSelect={setPath} />
      </aside>
      <section className="files-main">
        {selected === null ? (
          <CommitChanges repo={repo} commit={commit} onOpen={setPath} fallback={fallback} />
        ) : !entry ? (
          <Empty title={`${selected} does not exist at ${commit.short_hash}.`}>
            <button className="btn btn-sm" onClick={() => setPath(null)}>
              Show commit changes
            </button>
          </Empty>
        ) : entry.type === "file" ? (
          <FileView
            key={`${commit.commit_hash}:${selected}`}
            repo={repo}
            commit={commit}
            path={selected}
            size={entry.size}
            isHead={isHead}
            onCommitted={onCommitted}
            onDeleted={() => setPath(null)}
          />
        ) : (
          <LinkView key={`${commit.commit_hash}:${selected}`} repo={repo} commit={commit} path={selected} link={entry} isHead={isHead} onCommitted={onCommitted} />
        )}
      </section>
      {modal === "file" && (
        <NewFileModal
          repo={repo}
          parent={commit.commit_hash}
          onClose={() => setModal(null)}
          onDone={(p) => {
            onCommitted();
            setPath(p);
          }}
        />
      )}
      {modal === "link" && (
        <AddLinkModal
          repo={repo}
          parent={commit.commit_hash}
          onClose={() => setModal(null)}
          onDone={(p) => {
            onCommitted();
            setPath(p);
          }}
        />
      )}
    </div>
  );
}

function CommitChanges({
  repo,
  commit,
  onOpen,
  fallback,
}: {
  repo: Repo;
  commit: Commit;
  onOpen: (p: string) => void;
  fallback?: string;
}) {
  const [changes, setChanges] = useState<DiffChange[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    setChanges(null);
    hub.diff(repo.owner, repo.handle, commit.commit_hash).then((d) => setChanges(d.changes), setError);
  }, [repo.owner, repo.handle, commit.commit_hash]);
  return (
    <div className="card pad-lg">
      <div className="commit-head">
        <div>
          <h3 className="commit-title">{commit.message || <span className="muted">(no message)</span>}</h3>
          <div className="muted small">
            <code>{commit.short_hash}</code> · #{commit.seq} by <Author name={commit.created_by} /> ·{" "}
            {new Date(commit.created_at).toLocaleString()}
            {commit.parent_commit_hash && (
              <>
                {" "}
                · parent <code>{short(commit.parent_commit_hash)}</code>
              </>
            )}
          </div>
        </div>
        {fallback && (
          <button className="btn btn-sm" onClick={() => onOpen(fallback)}>
            Open {fallback}
          </button>
        )}
      </div>
      <ErrorBox error={error} />
      {changes === null ? <Spinner /> : <DiffView changes={changes} />}
    </div>
  );
}

export function Author({ name }: { name: string }) {
  const bot = name.startsWith("agent:");
  return <span className={cx("author", bot && "author-agent")}>{bot ? `🤖 ${name}` : name}</span>;
}

function FileView({
  repo,
  commit,
  path,
  size,
  isHead,
  onCommitted,
  onDeleted,
}: {
  repo: Repo;
  commit: Commit;
  path: string;
  size: number;
  isHead: boolean;
  onCommitted: () => void;
  onDeleted: () => void;
}) {
  const toast = useToast();
  const [content, setContent] = useState<string | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [raw, setRaw] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [conflict, setConflict] = useState<ApiError | null>(null);
  const [theirs, setTheirs] = useState<DiffChange[] | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    hub.readFile(repo.owner, repo.handle, path, commit.commit_hash).then((f) => setContent(f.content), setError);
  }, [repo.owner, repo.handle, path, commit.commit_hash]);

  const save = async (rebase: boolean) => {
    if (draft === null) return;
    setSaving(true);
    setError(null);
    try {
      const r = await hub.commit(repo.owner, repo.handle, {
        files: { [path]: { content: draft } },
        parent_commit: commit.commit_hash,
        message: message || `Update ${path}`,
        rebase,
      });
      if (!r.created) toast("No changes to commit.", "info");
      else
        toast(
          <>
            Committed <code>{short(r.commit.commit_hash)}</code>
            {r.rebased && " (rebased onto newer commits)"}
          </>,
        );
      setDraft(null);
      setConflict(null);
      onCommitted();
    } catch (e) {
      if (e instanceof ApiError && e.isConflict) {
        setConflict(e);
        const head = e.payload.head_commit_hash as string | undefined;
        if (head) hub.diff(repo.owner, repo.handle, head, commit.commit_hash).then((d) => setTheirs(d.changes), () => {});
      } else setError(e);
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    if (!confirm(`Delete ${path}? This creates a new commit; history keeps the old version.`)) return;
    try {
      const r = await hub.commit(repo.owner, repo.handle, {
        files: { [path]: null },
        parent_commit: commit.commit_hash,
        message: `Delete ${path}`,
        rebase: true,
      });
      toast(<>Deleted {path} (<code>{short(r.commit.commit_hash)}</code>)</>);
      onDeleted();
      onCommitted();
    } catch (e) {
      setError(e);
    }
  };

  // Known up-front if their commits touched this file (then a path-level rebase would be refused).
  const conflictPaths =
    (conflict?.payload.conflicting_paths as string[] | undefined) ??
    (theirs?.some((c) => c.path === path) ? [path] : null);
  return (
    <div className="card file-card">
      <div className="file-head">
        <code className="file-path">{path}</code>
        <span className="muted small">{formatBytes(size)}</span>
        <span className="spacer" />
        {draft === null ? (
          <>
            <button className="btn btn-sm" onClick={() => setRaw(!raw)}>
              {raw ? "Preview" : "Raw"}
            </button>
            {isHead && content !== null && (
              <>
                <button className="btn btn-sm btn-primary" onClick={() => (setDraft(content), setMessage(""))}>
                  Edit
                </button>
                <button className="btn btn-sm btn-danger-ghost" onClick={remove}>
                  Delete
                </button>
              </>
            )}
          </>
        ) : (
          <span className="muted small">
            Editing on top of <code>{commit.short_hash}</code>
          </span>
        )}
      </div>
      <ErrorBox error={error} />
      {conflict && (
        <div className="conflict">
          <strong>Someone committed to this repo after you opened it</strong>{" "}
          {conflict.payload.head_commit_hash ? (
            <>
              (latest is now <code>{short(conflict.payload.head_commit_hash as string)}</code>)
            </>
          ) : null}
          .
          {conflictPaths ? (
            <p>
              They changed the same file (<code>{conflictPaths.join(", ")}</code>), so a path-level rebase isn't safe. Review
              their change below, copy what you need, then reload and re-apply.
            </p>
          ) : (
            <p>Your edit only touches this file. You can rebase it on top of their commit if they didn't change this file.</p>
          )}
          <div className="row gap">
            {!conflictPaths && (
              <button className="btn btn-sm btn-primary" onClick={() => save(true)} disabled={saving}>
                Rebase my edit onto latest
              </button>
            )}
            <button
              className="btn btn-sm"
              onClick={() => {
                setDraft(null);
                setConflict(null);
                onCommitted();
              }}
            >
              Discard my edit and reload
            </button>
          </div>
          {theirs && (
            <details open={!!conflictPaths}>
              <summary>Their changes</summary>
              <DiffView changes={theirs} />
            </details>
          )}
        </div>
      )}
      {draft !== null ? (
        <div className="edit-pane">
          <Editor path={path} value={draft} onChange={setDraft} />
          <div className="commit-bar">
            <input
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              placeholder={`Update ${path}`}
              aria-label="Commit message"
              onKeyDown={(e) => e.key === "Enter" && (e.metaKey || e.ctrlKey) && save(false)}
            />
            <button className="btn" onClick={() => (setDraft(null), setConflict(null))}>
              Cancel
            </button>
            <button className="btn btn-primary" onClick={() => save(false)} disabled={saving || draft === content}>
              {saving ? "Committing…" : "Commit"}
            </button>
          </div>
        </div>
      ) : content === null ? (
        <Spinner />
      ) : raw ? (
        <pre className="code-block">{content}</pre>
      ) : (
        <div className="preview">
          <FilePreview path={path} content={content} />
        </div>
      )}
    </div>
  );
}

function LinkView({
  repo,
  commit,
  path,
  link,
  isHead,
  onCommitted,
}: {
  repo: Repo;
  commit: Commit;
  path: string;
  link: LinkInfo;
  isHead: boolean;
  onCommitted: () => void;
}) {
  const toast = useToast();
  const [target, setTarget] = useState<Repo | null>(null);
  const [preview, setPreview] = useState<{ path: string; content: string } | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    if (link.error) return;
    hub.getRepo(link.owner, link.repo_handle).then(setTarget, setError);
    const main = link.type === "skill" ? "SKILL.md" : "AGENTS.md";
    hub
      .readFile(link.owner, link.repo_handle, main, link.commit_hash)
      .then((f) => setPreview({ path: main, content: f.content }))
      .catch(() => setPreview(null));
  }, [link]);

  const update = async (entry: Record<string, unknown> | null, msg: string) => {
    try {
      const r = await hub.commit(repo.owner, repo.handle, {
        files: { [path]: entry as never },
        parent_commit: commit.commit_hash,
        message: msg,
        rebase: true,
      });
      toast(<>{msg} (<code>{short(r.commit.commit_hash)}</code>)</>);
      onCommitted();
    } catch (e) {
      setError(e);
    }
  };
  const base = { type: link.type, owner: link.owner, repo_handle: link.repo_handle };
  const latest = target?.head?.commit_hash;
  const outdated = link.pinned && latest && latest !== link.commit_hash;

  return (
    <div className="card file-card">
      <div className="file-head">
        <code className="file-path">{path}</code>
        <span className="badge badge-link">{link.type} link</span>
        <span className="spacer" />
        {!link.error && (
          <Link className="btn btn-sm" to={hubLink(link.owner, link.repo_handle, link.pinned ? { commit: short(link.commit_hash) } : {})}>
            Open {link.owner}/{link.repo_handle} ↗
          </Link>
        )}
      </div>
      <div className="link-info">
        {link.error ? (
          <div className="error-box">{link.error}</div>
        ) : (
          <p>
            Mounts <strong>{`${link.owner}/${link.repo_handle}`}</strong>{" "}
            {link.pinned ? (
              <>
                pinned at <code>{short(link.commit_hash)}</code>
                {outdated && (
                  <span className="warn">
                    {" "}
                    · latest is <code>{short(latest)}</code>
                  </span>
                )}
              </>
            ) : (
              <>
                following <em>latest</em> (currently <code>{short(link.commit_hash)}</code>). Changes to the skill reach this
                agent immediately.
              </>
            )}
          </p>
        )}
        {isHead && !link.error && (
          <div className="row gap">
            {link.pinned ? (
              <>
                {outdated && (
                  <button className="btn btn-sm btn-primary" onClick={() => update({ ...base, commit_hash: latest }, `Bump ${path} to ${short(latest)}`)}>
                    Bump pin to latest
                  </button>
                )}
                <button className="btn btn-sm" onClick={() => update(base, `Unpin ${path}`)}>
                  Unpin (follow latest)
                </button>
              </>
            ) : (
              <button
                className="btn btn-sm"
                onClick={() => update({ ...base, commit_hash: link.commit_hash }, `Pin ${path} at ${short(link.commit_hash)}`)}
              >
                Pin to <code>{short(link.commit_hash)}</code>
              </button>
            )}
            <button className="btn btn-sm btn-danger-ghost" onClick={() => confirm(`Remove link ${path}?`) && update(null, `Remove link ${path}`)}>
              Remove link
            </button>
          </div>
        )}
      </div>
      <ErrorBox error={error} />
      {preview && (
        <div className="preview">
          <div className="muted small">
            {preview.path} at <code>{short(link.commit_hash)}</code>
          </div>
          <FilePreview path={preview.path} content={preview.content} />
        </div>
      )}
    </div>
  );
}
