import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, hub } from "../api/hub";
import type { EntryIn, Repo, RepoType, SearchResult } from "../api/types";
import { Empty, EnvPill, ErrorBox, Modal, Spinner, TypeBadge, useToast } from "../components/ui";
import { cx, hubLink, timeAgo } from "../util";

const SKILL_TEMPLATE = (name: string) => `---
name: ${name}
description: One sentence on when to use this skill.
---
# ${name}

## Procedure
1. …
`;

const AGENT_TEMPLATE = (name: string) => `# ${name}

You are ${name}, a helpful assistant.

## Operating instructions
- Lead with the answer, then the details.
- Save stable user preferences to \`memories/user/preferences.md\`.
`;

const TOOLS_TEMPLATE =
  JSON.stringify({ tools: ["memory_list", "memory_read", "memory_write", "memory_append", "memory_delete", "load_skill", "get_current_time"] }, null, 2) + "\n";

function CreateRepoModal({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const toast = useToast();
  const [type, setType] = useState<RepoType>("agent");
  const [handle, setHandle] = useState("");
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    const files: Record<string, EntryIn> =
      type === "skill"
        ? { "SKILL.md": { content: SKILL_TEMPLATE(handle) } }
        : { "AGENTS.md": { content: AGENT_TEMPLATE(handle) }, "tools.json": { content: TOOLS_TEMPLATE } };
    try {
      const { repo } = await hub.createRepo({
        repo_handle: handle,
        repo_type: type,
        description,
        tags: tags.split(",").map((t) => t.trim()).filter(Boolean),
        files,
        message: `Create ${type} ${handle}`,
      });
      toast(`Created ${repo.full_name}`);
      navigate(hubLink(repo.owner, repo.handle, { path: type === "skill" ? "SKILL.md" : "AGENTS.md" }));
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };

  return (
    <Modal
      title="New repo"
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={!handle || busy} onClick={submit}>
            {busy ? "Creating…" : `Create ${type}`}
          </button>
        </>
      }
    >
      <div className="segmented">
        {(["agent", "skill"] as RepoType[]).map((t) => (
          <button key={t} className={cx(type === t && "active")} onClick={() => setType(t)}>
            {t === "agent" ? "Agent" : "Skill"}
          </button>
        ))}
      </div>
      <p className="muted small">
        {type === "agent"
          ? "An agent repo holds AGENTS.md (instructions), tools.json, links to skills under skills/ and the agent's memories/."
          : "A skill repo holds SKILL.md (with name/description frontmatter) plus any supporting files."}
      </p>
      <label className="field">
        <span>Handle</span>
        <input
          autoFocus
          value={handle}
          onChange={(e) => setHandle(e.target.value.toLowerCase())}
          placeholder={type === "agent" ? "support-bot" : "summarize-tickets"}
          pattern="[a-z][a-z0-9-_]*"
        />
        <small className="muted">Lowercase letters, digits, - and _. Starts with a letter.</small>
      </label>
      <label className="field">
        <span>Description</span>
        <input value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>
      <label className="field">
        <span>Tags</span>
        <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="comma, separated" />
      </label>
      <ErrorBox error={error} />
    </Modal>
  );
}

function RepoCard({ repo }: { repo: Repo }) {
  const envs = repo.refs.filter((r) => r.is_environment);
  return (
    <Link to={hubLink(repo.owner, repo.handle)} className="card repo-card">
      <div className="repo-card-head">
        <TypeBadge type={repo.repo_type} />
        <span className="repo-name">
          <span className="muted">{repo.owner}/</span>
          {repo.handle}
        </span>
        <span className="spacer" />
        {envs.map((r) => (
          <EnvPill key={r.name} name={r.name} hash={r.commit_hash} />
        ))}
      </div>
      {repo.description && <p className="repo-desc">{repo.description}</p>}
      <div className="repo-card-foot muted small">
        {repo.head ? (
          <>
            <code>{repo.head.short_hash}</code>
            <span className="ellipsis">{repo.head.message}</span>
            <span>· {repo.head.created_by}</span>
            <span>· {timeAgo(repo.head.created_at)}</span>
          </>
        ) : (
          <span>empty</span>
        )}
        <span className="spacer" />
        {repo.tags.map((t) => (
          <span key={t} className="chip">
            {t}
          </span>
        ))}
        <span>{repo.num_commits} commits</span>
      </div>
    </Link>
  );
}

export function HubList() {
  const [params, setParams] = useSearchParams();
  const type = (params.get("type") as RepoType | null) ?? null;
  const query = params.get("q") ?? "";
  const [input, setInput] = useState(query);
  const [repos, setRepos] = useState<Repo[] | null>(null);
  const [results, setResults] = useState<SearchResult[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [creating, setCreating] = useState(false);
  const [showArchived, setShowArchived] = useState(false);

  useEffect(() => {
    const t = setTimeout(() => {
      const next = new URLSearchParams(params);
      if (input) next.set("q", input);
      else next.delete("q");
      if (next.toString() !== params.toString()) setParams(next, { replace: true });
    }, 250);
    return () => clearTimeout(t);
  }, [input]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let alive = true;
    setError(null);
    hub
      .listRepos({ repo_type: type ?? undefined, query: query || undefined, is_archived: showArchived ? null : false })
      .then((r) => alive && setRepos(r.repos))
      .catch((e) => alive && setError(e));
    if (query.length >= 2) {
      hub
        .search(query)
        .then((r) => alive && setResults(r))
        .catch((e) => alive && !(e instanceof ApiError && e.status === 422) && setError(e));
    } else setResults([]);
    return () => {
      alive = false;
    };
  }, [type, query, showArchived]);

  const setType = (t: RepoType | null) => {
    const next = new URLSearchParams(params);
    if (t) next.set("type", t);
    else next.delete("type");
    setParams(next);
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Context hub</h1>
          <p className="muted">
            Versioned agent and skill context. Every edit is a commit; environments (staging, production) point at commits.
          </p>
        </div>
        <button className="btn btn-primary" onClick={() => setCreating(true)}>
          + New repo
        </button>
      </div>
      <div className="toolbar">
        <div className="segmented">
          <button className={cx(!type && "active")} onClick={() => setType(null)}>
            All
          </button>
          <button className={cx(type === "agent" && "active")} onClick={() => setType("agent")}>
            Agents
          </button>
          <button className={cx(type === "skill" && "active")} onClick={() => setType("skill")}>
            Skills
          </button>
        </div>
        <input
          className="search"
          type="search"
          placeholder="Search repos and file contents…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          aria-label="Search"
        />
        <label className="check">
          <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} /> archived
        </label>
      </div>
      <ErrorBox error={error} />
      {repos === null ? (
        <Spinner label="Loading repos…" />
      ) : repos.length === 0 && results.length === 0 ? (
        <Empty title={query ? "No matches." : "No repos yet."}>
          {query ? "Try another search." : "Create one, or start the playground: it seeds a demo agent with two skills."}
        </Empty>
      ) : (
        <div className="repo-grid">
          {repos.map((r) => (
            <RepoCard key={r.id} repo={r} />
          ))}
        </div>
      )}
      {results.length > 0 && (
        <section className="section">
          <h2>Matches in files</h2>
          <div className="card list">
            {results.map((r) => (
              <Link
                key={`${r.owner}/${r.handle}/${r.path}`}
                to={hubLink(r.owner, r.handle, { path: r.path })}
                className="list-row search-row"
              >
                <div>
                  <TypeBadge type={r.repo_type} /> <strong>{`${r.owner}/${r.handle}`}</strong>{" "}
                  <code className="muted">{r.path}</code>
                </div>
                {r.matches.map((m) => (
                  <div key={m.line} className="match">
                    <span className="ln">{m.line}</span>
                    {m.text}
                  </div>
                ))}
              </Link>
            ))}
          </div>
        </section>
      )}
      {creating && <CreateRepoModal onClose={() => setCreating(false)} />}
    </div>
  );
}
