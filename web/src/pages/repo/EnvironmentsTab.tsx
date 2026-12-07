import { useEffect, useState } from "react";
import { hub } from "../../api/hub";
import type { DiffChange, Repo, TagEvent } from "../../api/types";
import { DiffView } from "../../components/DiffView";
import { ErrorBox, HashLink, Spinner, useToast } from "../../components/ui";
import { short, timeAgo } from "../../util";
import { PromoteModal } from "./modals";

export function EnvironmentsTab({ repo, environments, onChanged }: { repo: Repo; environments: string[]; onChanged: () => void }) {
  const toast = useToast();
  const [events, setEvents] = useState<TagEvent[] | null>(null);
  const [promote, setPromote] = useState<{ env: string; hash: string } | null>(null);
  const [compare, setCompare] = useState<{ env: string; changes: DiffChange[] | null } | null>(null);
  const [tagName, setTagName] = useState("");
  const [tagRef, setTagRef] = useState("latest");
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    hub.tagEvents(repo.owner, repo.handle).then(setEvents, setError);
  }, [repo]);

  const head = repo.head?.commit_hash ?? null;
  const ref = (name: string) => repo.refs.find((r) => r.name === name);

  const showCompare = (env: string, from: string) => {
    setCompare({ env, changes: null });
    hub.diff(repo.owner, repo.handle, "latest", from).then((d) => setCompare({ env, changes: d.changes }), setError);
  };

  const createTag = async () => {
    try {
      const r = await hub.setTag(repo.owner, repo.handle, tagName, tagRef);
      toast(
        <>
          Tagged <code>{short(r.tag.commit_hash)}</code> as {r.tag.name}
        </>,
      );
      setTagName("");
      onChanged();
    } catch (e) {
      setError(e);
    }
  };

  const removeTag = async (name: string) => {
    if (!confirm(`Delete tag ${name}?`)) return;
    try {
      await hub.deleteTag(repo.owner, repo.handle, name);
      toast(`Deleted tag ${name}`);
      onChanged();
    } catch (e) {
      setError(e);
    }
  };

  const customTags = repo.refs.filter((r) => !r.is_environment);
  return (
    <div className="env-layout">
      <ErrorBox error={error} />
      <div className="env-grid">
        <div className="card env-card">
          <div className="env-card-head">
            <span className="dot dot-latest" /> latest
          </div>
          <div className="env-hash">{head ? <HashLink owner={repo.owner} handle={repo.handle} hash={head} /> : "—"}</div>
          <div className="muted small">{repo.head?.message}</div>
          <div className="muted small">
            {repo.head?.created_by} · {timeAgo(repo.head?.created_at)}
          </div>
          <p className="muted small">Every commit lands here. Unpinned consumers and the agent's memory always use latest.</p>
        </div>
        {environments.map((env, i) => {
          const r = ref(env);
          const prev = i === 0 ? null : environments[i - 1];
          const prevRef = prev ? ref(prev) : null;
          return (
            <div key={env} className={`card env-card env-card-${env}`}>
              <div className="env-card-head">
                <span className={`dot dot-${env}`} /> {env}
              </div>
              <div className="env-hash">
                {r ? <HashLink owner={repo.owner} handle={repo.handle} hash={r.commit_hash} /> : <span className="muted">not set</span>}
                {r && r.commit_hash === head && <span className="chip chip-latest">= latest</span>}
              </div>
              {r && (
                <div className="muted small">
                  moved by {r.updated_by ?? "?"} · {timeAgo(r.updated_at)}
                </div>
              )}
              <div className="row gap wrap env-actions">
                {head && r?.commit_hash !== head && (
                  <button className="btn btn-sm btn-primary" onClick={() => setPromote({ env, hash: head })}>
                    Promote latest
                  </button>
                )}
                {prevRef && prevRef.commit_hash !== r?.commit_hash && (
                  <button className="btn btn-sm" onClick={() => setPromote({ env, hash: prevRef.commit_hash })}>
                    Promote {prev} ({short(prevRef.commit_hash)})
                  </button>
                )}
                {r && r.commit_hash !== head && (
                  <button className="btn btn-sm" onClick={() => showCompare(env, r.commit_hash)}>
                    What's new on latest?
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {compare && (
        <section className="section">
          <div className="section-head">
            <h3>
              Changes on latest not yet in {compare.env}
            </h3>
            <button className="icon-btn" onClick={() => setCompare(null)} aria-label="Close comparison">
              ×
            </button>
          </div>
          {compare.changes ? <DiffView changes={compare.changes} /> : <Spinner />}
        </section>
      )}

      <section className="section">
        <h3>Tags</h3>
        <div className="card pad">
          {customTags.length === 0 && <p className="muted small">No custom tags. Tags are names for commits, e.g. v1 or before-refactor.</p>}
          {customTags.map((t) => (
            <div key={t.name} className="row gap tag-row">
              <span className="chip">{t.name}</span>
              <HashLink owner={repo.owner} handle={repo.handle} hash={t.commit_hash} />
              <span className="muted small">
                {t.updated_by} · {timeAgo(t.updated_at)}
              </span>
              <span className="spacer" />
              <button className="btn btn-sm btn-danger-ghost" onClick={() => removeTag(t.name)}>
                Delete
              </button>
            </div>
          ))}
          <div className="row gap tag-form">
            <input value={tagName} onChange={(e) => setTagName(e.target.value.toLowerCase())} placeholder="tag name, e.g. v1" aria-label="Tag name" />
            <input value={tagRef} onChange={(e) => setTagRef(e.target.value)} placeholder="latest, tag or hash" aria-label="Tag target" />
            <button className="btn btn-sm" disabled={!tagName} onClick={createTag}>
              Create / move tag
            </button>
          </div>
        </div>
      </section>

      <section className="section">
        <h3>Promotion log</h3>
        {events === null ? (
          <Spinner />
        ) : events.length === 0 ? (
          <p className="muted">No tag changes yet.</p>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>When</th>
                <th>Tag</th>
                <th>From</th>
                <th>To</th>
                <th>By</th>
              </tr>
            </thead>
            <tbody>
              {events.map((e) => (
                <tr key={e.id}>
                  <td className="nowrap">{timeAgo(e.created_at)}</td>
                  <td>{e.name}</td>
                  <td>{e.from_commit_hash ? <HashLink owner={repo.owner} handle={repo.handle} hash={e.from_commit_hash} /> : "—"}</td>
                  <td>{e.to_commit_hash ? <HashLink owner={repo.owner} handle={repo.handle} hash={e.to_commit_hash} /> : <em>deleted</em>}</td>
                  <td>{e.actor}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      {promote && (
        <PromoteModal repo={repo} env={promote.env} target={promote.hash} onClose={() => setPromote(null)} onDone={onChanged} />
      )}
    </div>
  );
}
