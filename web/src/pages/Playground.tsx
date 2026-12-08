import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { apiFor, RUNTIMES } from "../api/agent";
import { hub } from "../api/hub";
import type {
  AgentEvent,
  ContextEvent,
  HubEvent,
  PlaygroundConfig,
  Repo,
  Runtime,
  ThreadSummary,
  Todo,
  ToolResult,
  TranscriptItem,
  WebhookStatus,
} from "../api/types";
import { Markdown } from "../components/Markdown";
import { Empty, ErrorBox, HashLink, Spinner, Tabs, TypeBadge, useToast } from "../components/ui";
import { cx, hubLink, inAppUrl, parseIdentifier, short, timeAgo } from "../util";

const SUGGESTIONS: Record<Runtime, string[]> = {
  classic: [
    "Remember that I prefer short answers",
    "My name is Ada and I work on payments",
    "What do you remember about me?",
    "Use the research notes skill to compare Postgres and MySQL",
    "What skills do you have?",
    "Forget that I prefer short answers",
  ],
  deepagent: [
    "Plan a comparison of Postgres and MySQL and delegate the research",
    "Remember that I prefer short answers",
    "My name is Ada and I work on payments",
    "What do you remember about me?",
    "Use the research notes skill to compare Postgres and MySQL",
    "Forget that I prefer short answers",
  ],
};

const TOOL_ICONS: Record<string, string> = {
  // classic runtime
  memory_list: "🗂",
  memory_read: "📖",
  memory_write: "🧠",
  memory_append: "🧠",
  memory_delete: "🧹",
  load_skill: "📘",
  get_current_time: "🕒",
  // deep agent: planning, subagents and the virtual filesystem
  write_todos: "📝",
  task: "🤖",
  ls: "🗂",
  read_file: "📖",
  write_file: "✍️",
  edit_file: "✏️",
  delete: "🧹",
  glob: "🔎",
  grep: "🔎",
};

const TODO_MARKS: Record<string, string> = { completed: "✓", in_progress: "▸", pending: "○" };

function TodoList({ todos }: { todos: Todo[] }) {
  return (
    <ul className="todos">
      {todos.map((t, i) => (
        <li key={i} className={cx("todo", `todo-${t.status}`)}>
          <span className="todo-mark">{TODO_MARKS[t.status] ?? "○"}</span>
          <span>{t.content}</span>
        </li>
      ))}
    </ul>
  );
}

/** The main agent's latest plan in a transcript (its last write_todos call). */
function planIn(items: TranscriptItem[]): Todo[] | null {
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i];
    if (it.role === "tool" && it.name === "write_todos" && !it.subagent && Array.isArray(it.input.todos)) return it.input.todos as Todo[];
  }
  return null;
}

// ---------------------------------------------------------------- transcript items
function ToolCard({ tool, running }: { tool: Partial<ToolResult> & { name: string; input: Record<string, unknown> }; running?: boolean }) {
  const [open, setOpen] = useState(false);
  const todos = tool.name === "write_todos" && Array.isArray(tool.input.todos) ? (tool.input.todos as Todo[]) : null;
  const input = tool.input;
  const target = todos
    ? `${todos.filter((t) => t.status === "completed").length}/${todos.length} done`
    : ((input.path ?? input.file_path ?? input.name ?? input.pattern ?? input.subagent_type ?? tool.path) as string | undefined);
  const commitUrl = inAppUrl(tool.url);
  return (
    <div className={cx("tool-card", tool.is_error && "tool-error", running && "tool-running", tool.subagent && "tool-sub")}>
      <button className="tool-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="tool-icon">{TOOL_ICONS[tool.name] ?? "🔧"}</span>
        {tool.subagent && (
          <span className="chip chip-sub" title="Called by a subagent, in its own context">
            {tool.subagent}
          </span>
        )}
        <code className="tool-name">{tool.name}</code>
        {target && <code className="tool-target">{String(target)}</code>}
        <span className="spacer" />
        {running && <Spinner />}
        {tool.is_error && <span className="text-error small">error</span>}
        <span className={cx("chev", open && "chev-open")}>›</span>
      </button>
      {todos && <TodoList todos={todos} />}
      {tool.commit_hash && commitUrl && (
        <div className="tool-commit">
          Saved to hub as commit{" "}
          <Link to={commitUrl} className="hash">
            {short(tool.commit_hash)}
          </Link>
        </div>
      )}
      {open && (
        <div className="tool-body">
          <div className="muted small">input</div>
          <pre className="code-block small">{JSON.stringify(tool.input, null, 2)}</pre>
          {tool.output !== undefined && (
            <>
              <div className="muted small">result</div>
              <pre className="code-block small">{tool.output}</pre>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function Item({ item }: { item: TranscriptItem }) {
  if (item.role === "user")
    return (
      <div className="msg msg-user">
        <div className="bubble">{item.text}</div>
      </div>
    );
  if (item.role === "assistant")
    return (
      <div className="msg msg-assistant">
        <div className="bubble">
          <Markdown text={item.text} />
        </div>
      </div>
    );
  if (item.role === "error") return <div className="msg-error">{item.text}</div>;
  return <ToolCard tool={item} />;
}

// ---------------------------------------------------------------- context inspector
function ContextPanel({ ctx, flash, todos }: { ctx: ContextEvent | null; flash: Set<string>; todos: Todo[] | null }) {
  if (!ctx) return <Spinner label="Loading context…" />;
  const { owner, handle } = parseIdentifier(ctx.agent);
  const memories = Object.entries(ctx.memories);
  return (
    <div className="ctx">
      <p className="muted small">
        What the agent sees on its next turn: instructions and skills at <strong>{ctx.requested_version}</strong>, memory always
        from <strong>latest</strong> (so a pinned production agent still learns).
        {ctx.filesystem && " The deep agent reaches all of it as files."}
      </p>
      <div className="ctx-row">
        <span>Instructions</span>
        <HashLink owner={owner} handle={handle} hash={ctx.instructions_commit} />
        <Link className="small" to={hubLink(owner, handle, { path: "AGENTS.md" })}>
          edit
        </Link>
      </div>
      <div className="ctx-row">
        <span>Memory</span>
        <HashLink owner={owner} handle={handle} hash={ctx.memory_commit} />
        <Link className="small" to={hubLink(owner, handle, { tab: "history" })}>
          history
        </Link>
      </div>
      {ctx.tools_config_error && <div className="error-box small">tools.json: {ctx.tools_config_error}</div>}

      {todos && todos.length > 0 && (
        <div className="ctx-section">
          <div className="ctx-title">Plan · {todos.filter((t) => t.status === "completed").length}/{todos.length}</div>
          <TodoList todos={todos} />
        </div>
      )}

      {ctx.filesystem && (
        <div className="ctx-section">
          <div className="ctx-title">Filesystem</div>
          {ctx.filesystem.map((m) => (
            <div key={m.path} className="mount">
              <code>{m.path}</code>
              <div className="muted small">
                {m.source} · {m.access}
              </div>
            </div>
          ))}
        </div>
      )}

      <details className="ctx-section">
        <summary>AGENTS.md</summary>
        <div className="ctx-md">
          <Markdown text={ctx.agents_md || "_empty_"} />
        </div>
      </details>

      <div className="ctx-section">
        <div className="ctx-title">Skills · {ctx.skills.length}</div>
        {ctx.skills.length === 0 && <div className="muted small">No skills linked.</div>}
        {ctx.skills.map((s) => {
          const id = parseIdentifier(s.repo);
          return (
            <div key={s.mount} className="ctx-skill">
              <div>
                <strong>{s.name}</strong>{" "}
                <Link className="small" to={hubLink(id.owner, id.handle)}>
                  {s.repo}
                </Link>{" "}
                <code className="small muted">
                  {short(s.commit_hash)}
                  {s.pinned ? " pinned" : ""}
                </code>
              </div>
              {s.error ? <div className="text-error small">{s.error}</div> : <div className="muted small">{s.description}</div>}
              {s.path && !s.error && <code className="small muted">{s.path}</code>}
            </div>
          );
        })}
      </div>

      <div className="ctx-section">
        <div className="ctx-title">Tools · {ctx.tools.length}</div>
        <div className="chips">
          {ctx.tools.map((t) => (
            <span key={t} className="chip">
              {TOOL_ICONS[t] ?? "🔧"} {t}
            </span>
          ))}
        </div>
      </div>

      {ctx.subagent_names && (
        <div className="ctx-section ctx-subagents">
          <div className="ctx-title">Subagents · {ctx.subagent_names.length}</div>
          <div className="chips">
            {ctx.subagent_names.map((n) => (
              <span key={n} className="chip">
                🤖 {n}
              </span>
            ))}
          </div>
          <div className="muted small">
            Reached with <code>task</code>. Linked agent repos become subagents, with their AGENTS.md as the prompt.
          </div>
        </div>
      )}

      <div className="ctx-section">
        <div className="ctx-title">Memory · {memories.length} files</div>
        {memories.length === 0 && <div className="muted small">Empty. Tell the agent something about yourself.</div>}
        {memories.map(([path, content]) => (
          <details key={path} className={cx("mem-file", flash.has(path) && "flash")} open={flash.has(path) || memories.length <= 2}>
            <summary>
              <code>{path}</code>
            </summary>
            <pre className="code-block small">{content}</pre>
          </details>
        ))}
      </div>
    </div>
  );
}

function ActivityPanel({
  events,
  webhook,
  agent,
  runtime,
}: {
  events: HubEvent[];
  webhook: WebhookStatus | null;
  agent: string;
  runtime: Runtime;
}) {
  return (
    <div className="activity">
      {webhook && !webhook.registered && (
        <div className="note small">
          The playground has not registered a hub webhook, so this feed is empty. Set <code>{RUNTIMES[runtime].publicUrlEnv}</code> to an
          address the hub can reach (e.g. <code>{RUNTIMES[runtime].publicUrl}</code>).
          {webhook.error && <div className="text-error">{webhook.error}</div>}
        </div>
      )}
      {webhook?.registered && (
        <p className="muted small">
          Live feed of <code>context_hub.commit.created.v1</code> webhooks received from the hub (signed, deduplicated).
        </p>
      )}
      {events.length === 0 && webhook?.registered && <Empty title="No commits yet.">Edit a file in the hub or chat with the agent.</Empty>}
      {[...events].reverse().map((e) => {
        const c = e.event.data.commit;
        if (!c)
          return (
            <div key={e.seq} className="event">
              <code>{e.event.type}</code> <span className="muted small">{timeAgo(e.received_at)}</span>
            </div>
          );
        const repo = `${c.repo_owner}/${c.repo_handle}`;
        return (
          <div key={e.seq} className={cx("event", repo === agent && "event-mine")}>
            <div className="row gap">
              <TypeBadge type={c.repo_type} />
              <Link to={hubLink(c.repo_owner, c.repo_handle)}>{repo}</Link>
              <Link className="hash" to={inAppUrl(c.url) ?? "#"}>
                {short(c.commit_hash)}
              </Link>
              <span className="spacer" />
              <span className="muted small">{timeAgo(e.received_at)}</span>
            </div>
            <div className="small">
              {c.message} <span className="muted">· {c.created_by}</span>
            </div>
            <div className="muted small">{c.files_changed.map((f) => `${f.action === "added" ? "+" : f.action === "removed" ? "−" : "~"}${f.path}`).join("  ")}</div>
          </div>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------- page
export function Playground() {
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  // Two runtimes, two services: each keeps its own threads; the hub (agents, memory) is shared.
  const runtime: Runtime = params.get("runtime") === "deepagent" ? "deepagent" : "classic";
  const api = apiFor(runtime);
  const [config, setConfig] = useState<PlaygroundConfig | null>(null);
  const [down, setDown] = useState(false); // the runtime's service is unreachable
  const [agents, setAgents] = useState<Repo[] | null>(null);
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [items, setItems] = useState<TranscriptItem[]>([]);
  const [streaming, setStreaming] = useState("");
  const [running, setRunning] = useState<{ id: string; name: string; input: Record<string, unknown>; subagent?: string | null }[]>([]);
  const [todos, setTodos] = useState<Todo[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [input, setInput] = useState("");
  const [ctx, setCtx] = useState<ContextEvent | null>(null);
  const [flash, setFlash] = useState<Set<string>>(new Set());
  const [events, setEvents] = useState<HubEvent[]>([]);
  const [webhook, setWebhook] = useState<WebhookStatus | null>(null);
  const [side, setSide] = useState<"context" | "activity">("context");
  const [error, setError] = useState<unknown>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const lastSeq = useRef(0);
  const createdThread = useRef<string | null>(null); // created by send(): its transcript is already on screen

  const agentId = params.get("agent") ?? config?.default_agent ?? null;
  const ready = config !== null;
  const threadId = params.get("thread");
  const [version, setVersion] = useState(params.get("version") ?? "latest");
  const agentRepo = agents?.find((a) => a.full_name === agentId) ?? null;

  const setParam = (k: string, v: string | null) => {
    const next = new URLSearchParams(params);
    if (v === null) next.delete(k);
    else next.set(k, v);
    setParams(next);
  };

  const switchRuntime = (r: Runtime) => {
    if (r === runtime) return;
    const next = new URLSearchParams();
    if (params.get("agent")) next.set("agent", params.get("agent")!);
    if (r !== "classic") next.set("runtime", r);
    setParams(next);
  };

  // the runtime's config (retried while its service is down)
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setConfig(null);
    setDown(false);
    setError(null);
    setCtx(null);
    setThreads([]);
    const load = () =>
      api.config().then(
        (c) => alive && (setConfig(c), setDown(false)),
        () => {
          if (!alive) return;
          setDown(true);
          timer = setTimeout(load, 3000);
        },
      );
    load();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [api]);

  // agent list (retry while the playground seeds the demo agent)
  const loadAgents = useCallback(() => hub.listRepos({ repo_type: "agent" }).then((r) => setAgents(r.repos)), []);
  useEffect(() => {
    loadAgents().catch(setError);
  }, [loadAgents]);
  useEffect(() => {
    if (agents && agents.length === 0) {
      const t = setTimeout(() => loadAgents().catch(() => {}), 2000);
      return () => clearTimeout(t);
    }
  }, [agents, loadAgents]);

  const loadThreads = useCallback(() => {
    if (agentId && ready) api.threads(agentId).then(setThreads, setError);
  }, [agentId, api, ready]);
  useEffect(loadThreads, [loadThreads]);

  // load a thread's transcript
  useEffect(() => {
    if (threadId && threadId === createdThread.current) {
      createdThread.current = null; // later visits to this thread load it normally
      return;
    }
    setStreaming("");
    setRunning([]);
    if (!threadId || !ready) {
      setTodos(null);
      return setItems([]);
    }
    api.getThread(threadId).then((t) => {
      setItems(t.transcript);
      setTodos(planIn(t.transcript));
      setVersion(t.version);
    }, setError);
  }, [threadId, api, ready]);

  // context preview: what the next turn would see
  const refreshContext = useCallback(() => {
    if (!agentId || !ready) return;
    api.context(agentId, version).then(setCtx, (e) => {
      setCtx(null);
      setError(e);
    });
  }, [agentId, version, api, ready]);
  useEffect(() => {
    if (agentRepo) refreshContext();
  }, [refreshContext, agentRepo]);

  // hub webhook feed (poll the playground service, which receives the webhooks)
  useEffect(() => {
    let alive = true;
    lastSeq.current = 0;
    setEvents([]);
    setWebhook(null);
    const poll = () =>
      api
        .hubEvents(lastSeq.current)
        .then((r) => {
          if (!alive) return;
          setWebhook(r.webhook);
          if (r.events.length) {
            lastSeq.current = r.events[r.events.length - 1].seq;
            setEvents((prev) => [...prev, ...r.events].slice(-100));
          }
        })
        .catch(() => {});
    poll();
    const t = setInterval(poll, 2000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [api]);

  // refresh the inspector when someone else changes this agent or one of its skills
  const watched = new Set([agentId, ...(ctx?.skills.map((s) => s.repo) ?? [])]);
  const lastEvent = events[events.length - 1];
  useEffect(() => {
    const c = lastEvent?.event.data.commit;
    if (!c || busy) return;
    if (watched.has(`${c.repo_owner}/${c.repo_handle}`)) refreshContext();
  }, [lastEvent?.seq]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [items, streaming, running]);

  const changeVersion = async (v: string) => {
    setVersion(v);
    if (threadId) await api.updateThread(threadId, { version: v }).catch(setError);
  };

  const newThread = () => {
    setParam("thread", null);
    setItems([]);
    setTodos(null);
  };

  const send = async (text: string) => {
    if (!text.trim() || busy || !agentId) return;
    setError(null);
    setBusy(true);
    setInput("");
    try {
      let id = threadId;
      if (!id) {
        const t = await api.createThread(agentId, version);
        id = t.id;
        createdThread.current = id;
        setParam("thread", id);
      }
      setItems((xs) => [...xs, { role: "user", text }]);
      const before = ctx?.memories ?? {};
      await api.sendMessage(id, text, version, (e: AgentEvent) => {
        switch (e.type) {
          case "context":
            setCtx(e);
            break;
          case "text_delta":
            setStreaming((s) => s + e.text);
            break;
          case "text_reset":
            setStreaming("");
            break;
          case "message":
            setStreaming("");
            setItems((xs) => [...xs, { role: "assistant", text: e.text, model: e.model }]);
            break;
          case "tool_call":
            setRunning((r) => [...r, { id: e.id, name: e.name, input: e.input, subagent: e.subagent }]);
            break;
          case "tool_result": {
            const { type: _t, ...result } = e;
            void _t;
            setRunning((r) => r.filter((x) => x.id !== e.id));
            setItems((xs) => [...xs, { role: "tool", ...result }]);
            break;
          }
          case "memory": {
            const changed = new Set(
              [...new Set([...Object.keys(before), ...Object.keys(e.memories)])].filter((p) => before[p] !== e.memories[p]),
            );
            setFlash(changed);
            setTimeout(() => setFlash(new Set()), 2500);
            setCtx((c) => (c ? { ...c, memories: e.memories, memory_commit: e.memory_commit } : c));
            break;
          }
          case "todos":
            setTodos(e.todos);
            break;
          case "error":
            setItems((xs) => [...xs, { role: "error", text: e.message }]);
            break;
          case "done":
            break;
        }
      });
    } catch (e) {
      setItems((xs) => [...xs, { role: "error", text: e instanceof Error ? e.message : String(e) }]);
    } finally {
      setBusy(false);
      setStreaming("");
      setRunning([]);
      loadThreads();
    }
  };

  const removeThread = async (id: string) => {
    await api.deleteThread(id).catch(setError);
    if (id === threadId) newThread();
    loadThreads();
  };

  const seed = async () => {
    const r = await api.seed();
    toast(r.created.length ? `Seeded ${r.created.join(", ")}` : "Demo repos already exist");
    loadAgents();
  };

  const versions = ["latest", ...(agentRepo?.refs.map((r) => r.name) ?? [])];
  return (
    <div className="playground">
      <aside className="pg-side">
        <div className="pg-config">
          <div className="field">
            <span>Runtime</span>
            <div className="segmented runtime-switch" role="group" aria-label="Runtime">
              {(Object.keys(RUNTIMES) as Runtime[]).map((r) => (
                <button
                  key={r}
                  type="button"
                  className={cx(r === runtime && "active")}
                  aria-pressed={r === runtime}
                  onClick={() => switchRuntime(r)}
                >
                  {RUNTIMES[r].label}
                </button>
              ))}
            </div>
          </div>
          <label className="field">
            <span>Agent</span>
            <select
              value={agentId ?? ""}
              onChange={(e) => setParams(runtime === "classic" ? { agent: e.target.value } : { agent: e.target.value, runtime })}
              aria-label="Agent"
            >
              {agents?.map((a) => (
                <option key={a.id} value={a.full_name}>
                  {a.full_name}
                </option>
              ))}
              {agentId && !agentRepo && <option value={agentId}>{agentId}</option>}
            </select>
          </label>
          <label className="field">
            <span>Version</span>
            <select value={version} onChange={(e) => changeVersion(e.target.value)} aria-label="Version">
              {versions.map((v) => (
                <option key={v} value={v}>
                  {v}
                  {v !== "latest" ? ` (${short(agentRepo?.refs.find((r) => r.name === v)?.commit_hash)})` : ""}
                </option>
              ))}
              {!versions.includes(version) && <option value={version}>{version}</option>}
            </select>
          </label>
          {config && (
            <div className={cx("llm-badge", config.llm === "claude" ? "llm-claude" : "llm-scripted")}>
              {config.llm === "claude" ? `Claude · ${config.model}` : "Offline scripted model"}
            </div>
          )}
          {config?.framework && <div className="muted small runtime-framework">{config.framework} · LangGraph</div>}
          {config?.llm === "scripted" && (
            <p className="muted small">
              No Anthropic credentials found, so a deterministic offline model drives the same tool loop. Set{" "}
              <code>ANTHROPIC_API_KEY</code> to use Claude.
            </p>
          )}
        </div>
        <button className="btn btn-primary btn-block" onClick={newThread}>
          + New chat
        </button>
        <div className="thread-list">
          {threads.map((t) => (
            <div key={t.id} className={cx("thread", t.id === threadId && "thread-active")}>
              <button className="thread-btn" onClick={() => setParam("thread", t.id)}>
                <span className="ellipsis">{t.title || "New chat"}</span>
                <span className="muted small">
                  {t.version} · {timeAgo(t.updated_at)}
                </span>
              </button>
              <button className="icon-btn" onClick={() => removeThread(t.id)} aria-label="Delete chat">
                ×
              </button>
            </div>
          ))}
        </div>
      </aside>

      <section className="pg-chat">
        {down ? (
          <div className="note service-down">
            The {RUNTIMES[runtime].label.toLowerCase()} playground service is not reachable (
            <code>{RUNTIMES[runtime].base.replace(/\/api$/, "/")}</code>). Start it with <code>{RUNTIMES[runtime].start}</code>
            {runtime === "deepagent" && (
              <>
                {" "}
                or <code>docker compose up deepagent</code>
              </>
            )}
            ; this page retries on its own.
            {runtime !== "classic" && (
              <>
                {" "}
                <button className="link-btn" onClick={() => switchRuntime("classic")}>
                  Switch to the classic playground
                </button>
              </>
            )}
          </div>
        ) : (
          <ErrorBox error={error} />
        )}
        {agents && agents.length === 0 && (
          <Empty title="No agents in the hub yet.">
            The playground seeds a demo agent at startup.{" "}
            <button className="link-btn" onClick={seed}>
              Seed now
            </button>
          </Empty>
        )}
        <div className="messages">
          {items.length === 0 && !busy && agentRepo && (
            <div className="welcome">
              <h2>Chat with {agentRepo.handle}</h2>
              {runtime === "deepagent" ? (
                <p className="muted">
                  {agentRepo.description} This runtime is a LangChain deep agent: its hub repo is mounted as files (
                  <code>/memories/</code>, <code>/skills/</code>), it plans with a todo list and can hand work to subagents. Every file it
                  writes under <code>/memories/</code> is a hub commit; everything else is scratch space in this thread.
                </p>
              ) : (
                <p className="muted">
                  {agentRepo.description} Its instructions, skills and memory live in the hub. Watch the inspector on the right: when the
                  agent learns something, it commits to <code>memories/</code>.
                </p>
              )}
              <div className="suggestions">
                {SUGGESTIONS[runtime].map((s) => (
                  <button key={s} className="suggestion" onClick={() => send(s)}>
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}
          {items.map((it, i) => (
            <Item key={i} item={it} />
          ))}
          {running.map((t) => (
            <ToolCard key={t.id} tool={t} running />
          ))}
          {streaming && (
            <div className="msg msg-assistant">
              <div className="bubble">
                <Markdown text={streaming} />
                <span className="cursor" />
              </div>
            </div>
          )}
          {busy && !streaming && running.length === 0 && (
            <div className="msg msg-assistant">
              <div className="bubble typing">
                <span />
                <span />
                <span />
              </div>
            </div>
          )}
          <div ref={bottom} />
        </div>
        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            send(input);
          }}
        >
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={agentRepo ? `Message ${agentRepo.handle} (${version})…` : "Waiting for an agent…"}
            rows={2}
            disabled={!agentRepo}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send(input);
              }
            }}
            aria-label="Message"
          />
          <button className="btn btn-primary" disabled={busy || !input.trim() || !agentRepo}>
            {busy ? "…" : "Send"}
          </button>
        </form>
      </section>

      <aside className="pg-inspector">
        <Tabs
          tabs={[
            { id: "context", label: "Context" },
            { id: "activity", label: `Hub activity${events.length ? ` · ${events.length}` : ""}` },
          ]}
          active={side}
          onChange={setSide}
        />
        <div className="pg-inspector-body">
          {side === "context" ? (
            <ContextPanel ctx={ctx} flash={flash} todos={runtime === "deepagent" ? todos : null} />
          ) : (
            <ActivityPanel events={events} webhook={webhook} agent={agentId ?? ""} runtime={runtime} />
          )}
        </div>
      </aside>
    </div>
  );
}
