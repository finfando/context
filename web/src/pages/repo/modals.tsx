import { useEffect, useState } from "react";
import { hub } from "../../api/hub";
import type { DiffChange, Repo } from "../../api/types";
import { DiffView } from "../../components/DiffView";
import { LazyEditor as Editor } from "../../components/LazyEditor";
import { ErrorBox, Modal, Spinner, useToast } from "../../components/ui";
import { short } from "../../util";

/** Promote = move an environment tag. Shows exactly what will change for consumers of that environment. */
export function PromoteModal({
  repo,
  env,
  target,
  onClose,
  onDone,
}: {
  repo: Repo;
  env: string;
  target: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const toast = useToast();
  const current = repo.refs.find((r) => r.name === env)?.commit_hash ?? null;
  const [changes, setChanges] = useState<DiffChange[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!current) return setChanges([]);
    hub
      .diff(repo.owner, repo.handle, target, current)
      .then((d) => setChanges(d.changes))
      .catch(setError);
  }, [repo.owner, repo.handle, target, current]);

  const confirm = async () => {
    setBusy(true);
    try {
      await hub.setTag(repo.owner, repo.handle, env, target);
      toast(
        <>
          Promoted <code>{short(target)}</code> to <strong>{env}</strong>
        </>,
      );
      onDone();
      onClose();
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };

  const same = current === target;
  // Agents read memories/ from latest whatever the environment, so promotion doesn't affect them.
  const isMemory = (path: string) => repo.repo_type === "agent" && (path === "memories" || path.startsWith("memories/"));
  const shown = (changes ?? []).filter((c) => !isMemory(c.path));
  const hiddenMemory = (changes ?? []).length - shown.length;
  return (
    <Modal
      wide
      title={
        <>
          Promote to <span className={`env-text env-${env}`}>{env}</span>
        </>
      }
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={confirm} disabled={busy || same}>
            {busy ? "Promoting…" : `Move ${env} → ${short(target)}`}
          </button>
        </>
      }
    >
      <p>
        <strong>{env}</strong> currently points at <code>{current ? short(current) : "nothing"}</code>. After promotion, every
        consumer pulling <code>{`${repo.full_name}:${env}`}</code> gets <code>{short(target)}</code>.
        {repo.repo_type === "agent" && (
          <span className="muted">
            {" "}
            Memory is not pinned by environments: agents always read and write memories on latest.
          </span>
        )}
      </p>
      <ErrorBox error={error} />
      {same ? (
        <div className="muted pad">{env} already points at this commit.</div>
      ) : !current ? (
        <div className="muted pad">First promotion to {env}.</div>
      ) : changes === null ? (
        <Spinner label="Computing changes…" />
      ) : (
        <>
          <DiffView changes={shown} />
          {hiddenMemory > 0 && (
            <p className="muted small">
              {hiddenMemory} memory file change{hiddenMemory > 1 ? "s" : ""} not shown: the agent already uses them on every
              version.
            </p>
          )}
        </>
      )}
    </Modal>
  );
}

/** Restore = new HEAD commit with an old tree. For agents, memories/ is kept by default. */
export function RestoreModal({
  repo,
  target,
  onClose,
  onDone,
}: {
  repo: Repo;
  target: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const toast = useToast();
  const [keepMemories, setKeepMemories] = useState(repo.repo_type === "agent");
  const [message, setMessage] = useState(`Restore ${short(target)}`);
  const [changes, setChanges] = useState<DiffChange[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    hub
      .diff(repo.owner, repo.handle, target, "latest")
      .then((d) => setChanges(d.changes))
      .catch(setError);
  }, [repo.owner, repo.handle, target]);

  const shown = (changes ?? []).filter((c) => !(keepMemories && (c.path === "memories" || c.path.startsWith("memories/"))));
  const confirm = async () => {
    setBusy(true);
    try {
      const r = await hub.restore(repo.owner, repo.handle, target, keepMemories ? ["memories"] : [], message);
      toast(r.created ? <>Restored as new commit <code>{short(r.commit.commit_hash)}</code></> : "Already identical, nothing to do.", r.created ? "ok" : "info");
      onDone();
      onClose();
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };

  return (
    <Modal
      wide
      title={`Restore ${short(target)}`}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={confirm} disabled={busy}>
            {busy ? "Restoring…" : "Create restore commit"}
          </button>
        </>
      }
    >
      <p className="muted">
        Restoring never rewrites history: it creates a new commit on top of latest whose files match{" "}
        <code>{short(target)}</code>. Environments don't move until you promote.
      </p>
      {repo.repo_type === "agent" && (
        <label className="check">
          <input type="checkbox" checked={keepMemories} onChange={(e) => setKeepMemories(e.target.checked)} /> Keep current{" "}
          <code>memories/</code> (don't make the agent forget what it learned since)
        </label>
      )}
      <label className="field">
        <span>Commit message</span>
        <input value={message} onChange={(e) => setMessage(e.target.value)} />
      </label>
      <ErrorBox error={error} />
      {changes === null ? <Spinner label="Computing changes…" /> : <DiffView changes={shown} />}
    </Modal>
  );
}

export function NewFileModal({
  repo,
  parent,
  onClose,
  onDone,
}: {
  repo: Repo;
  parent: string | null;
  onClose: () => void;
  onDone: (path: string) => void;
}) {
  const toast = useToast();
  const [path, setPath] = useState("");
  const [content, setContent] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      const r = await hub.commit(repo.owner, repo.handle, {
        files: { [path]: { content } },
        parent_commit: parent,
        message: message || `Add ${path}`,
        rebase: true,
      });
      toast(<>Committed <code>{short(r.commit.commit_hash)}</code></>);
      onDone(path.replace(/^\/+/, ""));
      onClose();
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };
  return (
    <Modal
      wide
      title="New file"
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={save} disabled={!path || busy}>
            {busy ? "Committing…" : "Commit file"}
          </button>
        </>
      }
    >
      <label className="field">
        <span>Path</span>
        <input autoFocus value={path} onChange={(e) => setPath(e.target.value)} placeholder="memories/user/notes.md" />
      </label>
      <Editor path={path || "new.md"} value={content} onChange={setContent} height="300px" />
      <label className="field">
        <span>Commit message</span>
        <input value={message} onChange={(e) => setMessage(e.target.value)} placeholder={path ? `Add ${path}` : ""} />
      </label>
      <ErrorBox error={error} />
    </Modal>
  );
}

/** Mount another repo (skill or sub-agent) at a path. Unpinned links follow the target's latest commit. */
export function AddLinkModal({
  repo,
  parent,
  onClose,
  onDone,
}: {
  repo: Repo;
  parent: string | null;
  onClose: () => void;
  onDone: (path: string) => void;
}) {
  const toast = useToast();
  const [targets, setTargets] = useState<Repo[] | null>(null);
  const [target, setTarget] = useState<string>("");
  const [path, setPath] = useState("");
  const [pin, setPin] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    hub
      .listRepos({ limit: 500 })
      .then((r) => setTargets(r.repos.filter((x) => x.id !== repo.id && x.head)))
      .catch(setError);
  }, [repo.id]);

  const chosen = targets?.find((t) => t.full_name === target);
  useEffect(() => {
    if (chosen) setPath(`${chosen.repo_type === "skill" ? "skills" : "agents"}/${chosen.handle}`);
  }, [chosen]);

  const save = async () => {
    if (!chosen) return;
    setBusy(true);
    try {
      const r = await hub.commit(repo.owner, repo.handle, {
        files: {
          [path]: {
            type: chosen.repo_type,
            owner: chosen.owner,
            repo_handle: chosen.handle,
            ...(pin && chosen.head ? { commit_hash: chosen.head.commit_hash } : {}),
          },
        },
        parent_commit: parent,
        message: `Link ${chosen.full_name} at ${path}`,
        rebase: true,
      });
      toast(<>Linked {chosen.full_name} (<code>{short(r.commit.commit_hash)}</code>)</>);
      onDone(path);
      onClose();
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };

  return (
    <Modal
      title="Link a skill or agent"
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={save} disabled={!chosen || !path || busy}>
            {busy ? "Linking…" : "Add link"}
          </button>
        </>
      }
    >
      {targets === null ? (
        <Spinner />
      ) : (
        <label className="field">
          <span>Repo</span>
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">Choose…</option>
            {targets.map((t) => (
              <option key={t.id} value={t.full_name}>
                {t.repo_type}: {t.full_name}
              </option>
            ))}
          </select>
        </label>
      )}
      <label className="field">
        <span>Mount path</span>
        <input value={path} onChange={(e) => setPath(e.target.value)} />
      </label>
      <label className="check">
        <input type="checkbox" checked={pin} onChange={(e) => setPin(e.target.checked)} /> Pin to the current commit
        {chosen?.head && <code>{chosen.head.short_hash}</code>}
        <span className="muted">(otherwise follows the skill's latest)</span>
      </label>
      <ErrorBox error={error} />
    </Modal>
  );
}
