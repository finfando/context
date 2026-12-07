import { useCallback, useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { hub } from "../api/hub";
import type { Commit, Repo, TreeItem } from "../api/types";
import { Empty, EnvPill, ErrorBox, Spinner, Tabs, TypeBadge } from "../components/ui";
import { hubLink, short, timeAgo } from "../util";
import { EnvironmentsTab } from "./repo/EnvironmentsTab";
import { FilesTab } from "./repo/FilesTab";
import { HistoryTab } from "./repo/HistoryTab";
import { SettingsTab } from "./repo/SettingsTab";

type Tab = "files" | "history" | "environments" | "settings";

let environmentsCache: string[] | null = null;

export function RepoPage() {
  const { owner = "", handle = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as Tab | null) ?? "files";
  const version = params.get("commit");
  const path = params.get("path");

  const [repo, setRepo] = useState<Repo | null>(null);
  const [view, setView] = useState<{ commit: Commit; entries: TreeItem[] } | null>(null);
  const [environments, setEnvironments] = useState<string[]>(environmentsCache ?? ["staging", "production"]);
  const [error, setError] = useState<unknown>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = useCallback(() => setReloadKey((k) => k + 1), []);

  useEffect(() => {
    if (!environmentsCache)
      hub
        .info()
        .then((i) => {
          environmentsCache = i.environments;
          setEnvironments(i.environments);
        })
        .catch(() => {});
  }, []);

  useEffect(() => {
    let alive = true;
    setError(null);
    (async () => {
      const r = await hub.getRepo(owner, handle);
      const v = r.head ? await hub.getCommit(owner, handle, version ?? "latest") : null;
      if (alive) {
        setRepo(r);
        setView(v);
      }
    })().catch((e) => alive && setError(e));
    return () => {
      alive = false;
    };
  }, [owner, handle, version, reloadKey]);

  const update = (changes: Record<string, string | null>, replace = false) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v === null) next.delete(k);
      else next.set(k, v);
    }
    setParams(next, { replace });
  };

  /** After a commit, jump to latest (the new commit) and refresh. */
  const onCommitted = () => {
    if (version) update({ commit: null });
    reload();
  };

  if (error && !repo) return <div className="page"><ErrorBox error={error} /></div>;
  if (!repo) return <div className="page"><Spinner label="Loading…" /></div>;

  const isHead = !!view && view.commit.commit_hash === repo.head?.commit_hash;
  const envRefs = repo.refs.filter((r) => r.is_environment);
  const viewingLabel = version ? (repo.refs.some((r) => r.name === version) ? version : short(view?.commit.commit_hash)) : "latest";

  return (
    <div className="page page-wide">
      <div className="crumbs">
        <Link to="/hub">Context hub</Link> / <span>{repo.owner}</span> /
      </div>
      <div className="repo-head">
        <div className="repo-title">
          <TypeBadge type={repo.repo_type} />
          <h1>{repo.handle}</h1>
          {repo.is_archived && <span className="chip">archived</span>}
        </div>
        <div className="row gap">
          {envRefs.map((r) => (
            <EnvPill key={r.name} name={r.name} hash={r.commit_hash} to={hubLink(repo.owner, repo.handle, { commit: r.name })} />
          ))}
          {repo.repo_type === "agent" && (
            <Link className="btn btn-primary" to={`/playground?agent=${encodeURIComponent(repo.full_name)}`}>
              Chat with this agent
            </Link>
          )}
        </div>
      </div>
      {repo.description && <p className="muted repo-sub">{repo.description}</p>}

      <div className="version-bar">
        <label>
          <span className="muted small">Viewing</span>
          <select
            value={version ?? "latest"}
            onChange={(e) => update({ commit: e.target.value === "latest" ? null : e.target.value, path: path })}
            aria-label="Version"
          >
            <option value="latest">latest{repo.head ? ` (${repo.head.short_hash})` : ""}</option>
            {repo.refs.map((r) => (
              <option key={r.name} value={r.name}>
                {r.name} ({short(r.commit_hash)})
              </option>
            ))}
            {version && !repo.refs.some((r) => r.name === version) && <option value={version}>commit {short(view?.commit.commit_hash ?? version)}</option>}
          </select>
        </label>
        {view && (
          <span className="muted small ellipsis">
            <code>{view.commit.short_hash}</code> {view.commit.message} · {view.commit.created_by} · {timeAgo(view.commit.created_at)}
          </span>
        )}
        <span className="spacer" />
        {view && !isHead && (
          <span className="readonly-note">
            Read-only: viewing {viewingLabel}, not latest.{" "}
            <button className="link-btn" onClick={() => update({ commit: null })}>
              Go to latest
            </button>
          </span>
        )}
      </div>

      <Tabs<Tab>
        tabs={[
          { id: "files", label: "Files" },
          { id: "history", label: `History · ${repo.num_commits}` },
          { id: "environments", label: "Environments & tags" },
          { id: "settings", label: "Settings" },
        ]}
        active={tab}
        onChange={(t) => update({ tab: t === "files" ? null : t })}
      />
      <ErrorBox error={error} />
      <div className="tab-body">
        {tab === "files" &&
          (view ? (
            <FilesTab
              repo={repo}
              commit={view.commit}
              entries={view.entries}
              isHead={isHead}
              path={path}
              setPath={(p) => update({ path: p })}
              onCommitted={onCommitted}
            />
          ) : (
            <Empty title="This repo has no commits yet." />
          ))}
        {tab === "history" && (
          <HistoryTab
            repo={repo}
            environments={environments}
            focus={version}
            onBrowse={(hash) => update({ tab: null, commit: short(hash), path: null })}
            onChanged={onCommitted}
          />
        )}
        {tab === "environments" && <EnvironmentsTab repo={repo} environments={environments} onChanged={reload} />}
        {tab === "settings" && <SettingsTab key={repo.updated_at} repo={repo} onChanged={reload} />}
      </div>
    </div>
  );
}
