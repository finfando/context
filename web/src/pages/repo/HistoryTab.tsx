import { useEffect, useState } from "react";
import { hub } from "../../api/hub";
import type { Commit, DiffChange, Repo } from "../../api/types";
import { DiffView } from "../../components/DiffView";
import { EnvPill, ErrorBox, Spinner } from "../../components/ui";
import { cx, short, timeAgo } from "../../util";
import { Author } from "./FilesTab";
import { PromoteModal, RestoreModal } from "./modals";

type Filter = "all" | "humans" | "agents";

export function HistoryTab({
  repo,
  environments,
  focus,
  onBrowse,
  onChanged,
}: {
  repo: Repo;
  environments: string[];
  focus: string | null;
  onBrowse: (hash: string) => void;
  onChanged: () => void;
}) {
  const [commits, setCommits] = useState<Commit[] | null>(null);
  const [total, setTotal] = useState(0);
  const [filter, setFilter] = useState<Filter>("all");
  const [open, setOpen] = useState<string | null>(null);
  const [diffs, setDiffs] = useState<Record<string, DiffChange[]>>({});
  const [promote, setPromote] = useState<{ env: string; hash: string } | null>(null);
  const [restore, setRestore] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const load = (offset = 0) =>
    hub
      .listCommits(repo.owner, repo.handle, 100, offset)
      .then((r) => {
        setTotal(r.total);
        setCommits((prev) => (offset === 0 ? r.commits : [...(prev ?? []), ...r.commits]));
      })
      .catch(setError);

  useEffect(() => {
    load(0);
  }, [repo.owner, repo.handle, repo.head?.commit_hash, repo.refs.map((r) => r.name + r.commit_hash).join()]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (focus && commits) {
      const c = commits.find((x) => x.commit_hash.startsWith(focus));
      if (c) toggle(c.commit_hash, true);
    }
  }, [focus, commits === null]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggle = (hash: string, forceOpen = false) => {
    const next = !forceOpen && open === hash ? null : hash;
    setOpen(next);
    if (next && !diffs[next])
      hub.diff(repo.owner, repo.handle, next).then((d) => setDiffs((m) => ({ ...m, [next]: d.changes })), setError);
  };

  const shown = (commits ?? []).filter((c) =>
    filter === "all" ? true : filter === "agents" ? c.created_by.startsWith("agent:") : !c.created_by.startsWith("agent:"),
  );

  return (
    <div>
      <div className="toolbar">
        <div className="segmented">
          {(["all", "humans", "agents"] as Filter[]).map((f) => (
            <button key={f} className={cx(filter === f && "active")} onClick={() => setFilter(f)}>
              {f === "all" ? "All commits" : f === "humans" ? "By people" : "By agents"}
            </button>
          ))}
        </div>
        <span className="muted small">{total} commits</span>
      </div>
      <ErrorBox error={error} />
      {commits === null ? (
        <Spinner />
      ) : (
        <div className="card list">
          {shown.map((c) => (
            <div key={c.id} className={cx("commit-row", open === c.commit_hash && "commit-open")} id={`c-${c.short_hash}`}>
              <div className="commit-line">
                <button className="commit-toggle" onClick={() => toggle(c.commit_hash)} aria-expanded={open === c.commit_hash}>
                  <span className={cx("chev", open === c.commit_hash && "chev-open")}>›</span>
                  <code className="hash">{c.short_hash}</code>
                  <span className="commit-msg">{c.message || <span className="muted">(no message)</span>}</span>
                </button>
                <span className="commit-tags">
                  {c.tags.map((t) => (
                    <EnvPill key={t} name={t} />
                  ))}
                  {repo.head?.commit_hash === c.commit_hash && <span className="chip chip-latest">latest</span>}
                </span>
                <span className="muted small nowrap">
                  <Author name={c.created_by} /> · {timeAgo(c.created_at)}
                </span>
              </div>
              <div className="commit-files muted small">
                {c.files_changed.slice(0, 6).map((f) => (
                  <span key={f.path} className={cx("file-chip", `action-${f.action}`)}>
                    {f.action === "added" ? "+" : f.action === "removed" ? "−" : "~"} {f.path}
                  </span>
                ))}
                {c.files_changed.length > 6 && <span>+{c.files_changed.length - 6} more</span>}
              </div>
              {open === c.commit_hash && (
                <div className="commit-detail">
                  <div className="row gap wrap">
                    <button className="btn btn-sm" onClick={() => onBrowse(c.commit_hash)}>
                      Browse files at {c.short_hash}
                    </button>
                    {environments.map((env) => (
                      <button
                        key={env}
                        className="btn btn-sm"
                        onClick={() => setPromote({ env, hash: c.commit_hash })}
                        disabled={repo.refs.some((r) => r.name === env && r.commit_hash === c.commit_hash)}
                      >
                        Promote to {env}
                      </button>
                    ))}
                    {repo.head?.commit_hash !== c.commit_hash && (
                      <button className="btn btn-sm" onClick={() => setRestore(c.commit_hash)}>
                        Restore this version
                      </button>
                    )}
                    <span className="muted small">
                      full hash <code>{c.commit_hash}</code>
                      {c.parent_commit_hash && (
                        <>
                          {" "}
                          · parent <code>{short(c.parent_commit_hash)}</code>
                        </>
                      )}
                    </span>
                  </div>
                  {diffs[c.commit_hash] ? <DiffView changes={diffs[c.commit_hash]} /> : <Spinner />}
                </div>
              )}
            </div>
          ))}
          {commits.length < total && (
            <button className="btn btn-block" onClick={() => load(commits.length)}>
              Load older commits
            </button>
          )}
        </div>
      )}
      {promote && (
        <PromoteModal repo={repo} env={promote.env} target={promote.hash} onClose={() => setPromote(null)} onDone={onChanged} />
      )}
      {restore && <RestoreModal repo={repo} target={restore} onClose={() => setRestore(null)} onDone={onChanged} />}
    </div>
  );
}
