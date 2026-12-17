# ctxhub

**A self-hostable, open alternative to [LangSmith Context Hub](https://docs.langchain.com/langsmith/use-the-context-hub):
versioned agent instructions, skills and memory, with environments, a web editor and two
playground agent runtimes (one on the Anthropic SDK, one on LangChain Deep Agents) that
keep their memory in the hub.**

Stack: Python (FastAPI, psycopg 3), PostgreSQL 16, React 19 (Vite, TypeScript).

![Playground: the agent saves a preference as a hub commit; the inspector shows the resolved context and memory](docs/screenshots/02-playground-memory.png)

The product requirements and every assumption made along the way are in
[docs/PRD.md](docs/PRD.md).

## What's inside

| Component | Path | What it does |
|---|---|---|
| **Hub server** | [`server/`](server/) | REST API on Postgres. Content-addressed commits, links between repos, tags and environments (`staging`, `production`), diff, restore, search, signed webhooks. Also serves a **LangSmith-compatible API** under `/langsmith`, so the official `langsmith` SDK works against it. |
| **Python SDK and CLI** | [`sdk/`](sdk/) | `ctxhub.Client` (push, pull, commit, diff, tag, promote, restore, search) and the `ctxhub` command (`pull` to a folder, edit, `push`). |
| **Playground agent** | [`playground/`](playground/) | Reference agent runtime. Each turn it pulls its instructions and skills from the hub at a chosen version and its memory from latest. When it learns something it **commits to `memories/` in its own repo**. It uses Claude through the Anthropic SDK, or an offline scripted model when no credentials are set. |
| **Deep Agent playground** | [`deepagent/`](deepagent/) | Alternative runtime built on [LangChain Deep Agents](https://github.com/langchain-ai/deepagents) (`deepagents` on LangGraph). The same hub repo is **mounted as the agent's filesystem**: `/memories/` writes are hub commits, `/skills/` is read-only at the thread's version. It also plans with `write_todos` and delegates with `task` to subagents (linked agent repos become subagents). Same HTTP API, so the web UI switches between the two. |
| **Web UI** | [`web/`](web/) | Context browser and editor (file tree, Markdown preview, editor, history, diffs, promote, tag, restore, conflicts), the agent chat with a live context inspector and a Classic / Deep Agent runtime switch, and webhook management. |

### Concepts

| Term | Meaning |
|---|---|
| **Agent repo** | `AGENTS.md` (instructions), `tools.json` (which tools are enabled), `skills/*` links, and `memories/` written by the agent. |
| **Skill repo** | `SKILL.md` with YAML frontmatter (`name`, `description`) plus any supporting files. |
| **Commit** | An immutable snapshot of a repo's whole file tree. It is identified by a SHA-256 hash, and any unique prefix of 4 or more characters works. History is linear. |
| **Link** | An entry that mounts another repo, such as `skills/research-notes → default/research-notes`. An unpinned link follows the target's latest commit; a link pinned to a `commit_hash` is reproducible. |
| **Environment** | A tag with promotion semantics (`staging`, `production`). Promoting moves the tag to a commit; nothing is copied. |
| **Identifier** | `owner/name:version`. The owner defaults to `default` (`-` means the same), and the version can be `latest`, an environment or tag, or a commit hash. |

## Quick start with Docker

```bash
cp .env.example .env          # optional: put ANTHROPIC_API_KEY=... in it to use Claude
docker compose up --build
```

Open **http://localhost:8080**. Compose starts Postgres, the hub API (`:8000`), the
playground agent (`:8001`), the Deep Agent playground (`:8002`) and the web UI (`:8080`,
nginx). The playground seeds a demo
agent, `default/assistant` ("Atlas"), linked to two skills and promoted to
`staging` and `production`. It also registers a webhook so the hub's commit events
appear in its activity feed.

### A five-minute tour

1. **Playground → "Remember that I prefer short answers".** The agent calls
   `memory_append`, and the tool card shows the hub commit it created. The memory file
   lights up in the inspector on the right.
2. **New chat → "hi".** The new thread greets you using what it remembered, because
   memory comes from the hub, not from the thread.
3. **Click the commit hash on the tool card.** It opens the commit in the hub: author
   `agent:assistant`, with a diff of `memories/user/preferences.md`.
4. **Context hub → default/assistant → AGENTS.md → Edit.** Change the instructions and
   commit. Then open **Environments & tags → Promote latest** on `production`. The dialog
   shows exactly what changes for production consumers.
5. **Playground → Version: production.** The inspector shows the instructions commit
   that production points at. Memory still comes from latest, so a pinned production
   agent keeps learning.
6. **Make a conflict.** Start editing `AGENTS.md`, change the same file from another tab
   or the CLI, then commit. You get a conflict banner with the other person's diff
   instead of a silent overwrite.
7. **Playground → Runtime: Deep Agent → "Plan a comparison of Postgres and MySQL and
   delegate the research".** The deep agent writes a todo list, hands the research to
   its `general-purpose` subagent (its tool calls are labelled and indented), and keeps
   the findings in a scratch file. Then ask "What do you remember about me?": both
   runtimes read the same `memories/` from the hub.

Without an Anthropic key the playground uses a deterministic **offline scripted model**.
It drives the same tool loop, so every hub interaction is real, but it only understands
simple phrasings ("remember that …", "my name is …", "what do you remember?",
"forget …", "use the research notes skill …", "what skills do you have?"). The Deep
Agent runtime has its own offline model that drives the real LangGraph graph, including
"plan … and delegate …".

## Run locally without Docker

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), Node 20+ and PostgreSQL 16.

```bash
make install                 # uv sync + npm ci
make pg                      # Postgres in Docker on :5432, or use your own (below)

# one terminal each
make hub                     # hub API          http://localhost:8000  (docs at /docs)
make playground              # playground agent http://localhost:8001
make deepagent               # Deep Agent       http://localhost:8002  (optional)
make web                     # web UI           http://localhost:5173
```

To use an existing Postgres instead of `make pg`:

```bash
sudo -u postgres psql -c "CREATE ROLE ctxhub LOGIN PASSWORD 'ctxhub' CREATEDB"
sudo -u postgres createdb -O ctxhub ctxhub
# or point DATABASE_URL at any database you own:
export DATABASE_URL=postgresql://user:pass@host:5432/dbname
```

The hub applies its migrations at startup. The playground keeps chat threads in its own
`playground` schema in the same database, and the Deep Agent keeps its threads and
LangGraph checkpoints in a `deepagent` schema. In development the web UI proxies `/api`
and `/langsmith` to `:8000`, `/agent/*` to `:8001` and `/deepagent/*` to `:8002` (see
[`web/vite.config.ts`](web/vite.config.ts)), just as nginx does in Docker.

### Using Claude

The playground uses Claude when it finds credentials (`PLAYGROUND_LLM=auto`, the default):

```bash
ant auth login               # or: export ANTHROPIC_API_KEY=sk-ant-...
make playground
```

In Docker, set `ANTHROPIC_API_KEY` in `.env`. The default model is `claude-opus-5-5` with
adaptive thinking, streaming, eager tool-input streaming and server-side model
fallbacks. Change it with `PLAYGROUND_MODEL` and `PLAYGROUND_EFFORT`
(`low` | `medium` | `high` | `xhigh` | `max`). Set `PLAYGROUND_LLM=scripted` to force
the offline model.

The Deep Agent reads the same credentials and has its own `DEEPAGENT_*` settings (same
defaults). It calls Claude through `langchain-anthropic` with adaptive thinking and
streaming. That integration has no server-side fallback, so when the model is
overloaded or unavailable LangChain's `ModelFallbackMiddleware` retries the call on
`DEEPAGENT_FALLBACK_MODEL` (`claude-opus-4-8`). Set `DEEPAGENT_FALLBACK_MODEL=` (empty)
to turn that off.

## The Deep Agent playground

[`deepagent/`](deepagent/) is a second agent runtime for the same hub, built with
`create_deep_agent` from [`deepagents`](https://github.com/langchain-ai/deepagents). It
serves the same HTTP and SSE API as the classic playground, so the web UI only needs a
runtime switch. What changes is how the agent reaches its context: instead of
`memory_*` and `load_skill` tools, the hub repo is **mounted into the deep agent's
virtual filesystem** through a `CompositeBackend`:

| Path the agent sees | Backed by | Access |
|---|---|---|
| `/memories/…` | `memories/…` in the agent's repo, at **latest** | Read-write. Every `write_file`, `edit_file` or `delete` is one hub commit by `agent:<handle>` (`parent_commit` + `rebase`, retried once on a conflict) |
| `/skills/<name>/…` | the linked skill repos, at the thread's **version** | Read-only, listed in the prompt by `SkillsMiddleware` (progressive disclosure) |
| anything else, e.g. `/workspace/notes.md` | the thread's LangGraph state | Scratch space, checkpointed with the thread, never committed |

![Deep Agent runtime: a plan with write_todos, a subagent call, and the hub mounted as a filesystem in the inspector](docs/screenshots/10-deepagent-plan.png)

On every turn the runtime resolves context from the hub exactly like the classic one,
then builds the graph:

* **Instructions**: `AGENTS.md` at the requested version plus a short runtime section
  that explains the mounts.
* **Memory**: memory files are loaded into the prompt by a `MemoryMiddleware` that
  re-reads them every turn (the stock one caches per thread, which would hide hub
  edits). Files over the `DEEPAGENT_MEMORY_INLINE_BYTES` budget stay on disk for
  `read_file`.
* **Planning and delegation**: `write_todos` keeps a plan in the graph state (shown in
  the inspector), and `task` starts a subagent in its own context. The built-in
  `general-purpose` subagent is always there. **Linked agent repos** (an agent entry in
  the repo) become named subagents, with their `AGENTS.md` as the prompt.
* **`tools.json`** keeps its meaning. Disabling `memory_write`, `memory_append` and
  `memory_delete` makes `/memories/` read-only, disabling `load_skill` unmounts
  `/skills/`, and `get_current_time` adds or removes that tool.
* **Persistence**: LangGraph's `PostgresSaver` checkpoints each thread (messages,
  scratch files, todos) in the `deepagent` schema. The UI transcript is kept beside it,
  and deleting a thread deletes its checkpoints.

```mermaid
sequenceDiagram
    autonumber
    participant W as Web UI
    participant D as Deep Agent service
    participant H as Hub API
    participant G as LangGraph (deep agent)
    participant C as Claude

    W->>D: POST /deepagent/api/threads/{id}/messages (SSE)
    D->>H: pull AGENTS.md + skills @ version, memories/ @ latest
    D-->>W: event: context (mounts, skills, subagents, memories)
    D->>G: create_deep_agent(backend = /memories/ → hub, /skills/ → snapshot, rest → state)
    G->>C: system prompt + memory + skills index, tools (todos, task, files)
    C-->>G: write_todos, task(general-purpose, …)
    G-->>D: stream "updates" + "messages" (subgraphs included)
    D-->>W: tool_call / tool_result (labelled by subagent), todos, text_delta
    C-->>G: edit_file /memories/user/preferences.md
    G->>H: POST …/commits {memories/user/preferences.md, parent, rebase}<br/>X-Ctxhub-Actor: agent:assistant
    D-->>W: tool_result with the commit link, memory
    G->>D: checkpoint (PostgresSaver, deepagent schema)
    D-->>W: message, done
```

## Screenshots

### The context hub

| | |
|---|---|
| ![Context hub: agent and skill repos with their environments, latest commit and tags](docs/screenshots/11-hub-list.png) | ![Searching repos and file contents](docs/screenshots/04-hub-list-search.png) |
| Agents and skills at a glance, with the commit each environment points at | Full-text search across repo names and file contents |
| ![File tree with linked skills and a rendered Markdown preview of AGENTS.md](docs/screenshots/12-hub-files.png) | ![Environments and tags: latest, staging and production with a promotion log](docs/screenshots/13-hub-environments.png) |
| The file tree shows skill links and the agent's `memories/`; Markdown renders in place | `latest`, `staging` and `production` side by side, with who moved each and when |

![Webhooks: signed commit events with delivery history](docs/screenshots/14-webhooks.png)

### Agents and history

| | |
|---|---|
| ![A memory commit written by the agent, opened from the chat](docs/screenshots/03-hub-memory-commit.png) | ![Conflict: someone else changed the same file](docs/screenshots/06-hub-conflict.png) |
| A memory commit by `agent:assistant`, opened from its tool card | Editing a file someone else just changed: their diff, no silent overwrite |
| ![Promote dialog with the diff production consumers will get](docs/screenshots/07-hub-promote.png) | ![History filtered by author with inline diffs](docs/screenshots/08-hub-history.png) |
| Promotion shows exactly what changes for consumers of the environment | History by people and by agents, with promote and restore per commit |

![Production thread with the hub activity feed](docs/screenshots/09-playground-activity.png)

## How it works

### 1. An agent turn: context from the hub, memory written back as a commit

The playground resolves context on every turn, so edits and promotions take effect on
the next message without a redeploy.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant W as Web UI
    participant P as Playground agent
    participant H as Hub API
    participant DB as Postgres
    participant C as Claude

    U->>W: "Remember that I prefer short answers"
    W->>P: POST /api/threads/{id}/messages (SSE stream opens)
    P->>H: GET /repos/default/assistant/directories?version=production&flatten=true
    H->>DB: resolve tag → commit, load tree and blobs, expand skill links
    H-->>P: AGENTS.md, tools.json, skills/*/SKILL.md (instructions commit)
    P->>H: GET …/directories?prefix=memories (latest)
    H-->>P: memories/* (memory commit)
    P-->>W: event: context (commits, skills, tools, memories)
    P->>C: messages.stream(system = AGENTS.md + skills index + memory, tools)
    C-->>P: text deltas, then tool_use memory_append(path, text)
    P-->>W: event: text_delta… then tool_call
    P->>H: POST …/commits {files, parent_commit: memory commit, rebase: true}<br/>X-Ctxhub-Actor: agent:assistant
    H->>DB: lock repo row, check paths, insert blobs, tree and commit,<br/>move head, enqueue webhook (one transaction)
    H-->>P: 201 {commit, url}
    P-->>W: event: tool_result (commit hash and link) and memory
    P->>C: tool_result
    C-->>P: final answer
    P->>DB: save thread (playground schema)
    P-->>W: event: message, then done
```

Instructions and skills come from the **requested version** (`latest`, `staging`,
`production` or a hash). Memory always comes from **latest**, and memory writes go to
latest, so promoting or rolling back instructions never erases what the agent learned.
Skills use progressive disclosure: the system prompt lists only each skill's `name` and
`description`, and the agent calls `load_skill` for the full text.

### 2. A person edits instructions and promotes them

```mermaid
sequenceDiagram
    autonumber
    actor E as Editor (person)
    participant W as Web UI
    participant H as Hub API
    participant P as Playground agent

    E->>W: Open AGENTS.md (viewing latest = c41)
    W->>H: GET …/files/AGENTS.md?version=c41
    E->>W: Edit, then Commit
    W->>H: POST …/commits {files: {AGENTS.md}, parent_commit: c41}
    H-->>W: 201 commit d7e (latest)
    E->>W: Environments → Promote latest to production
    W->>H: GET …/diff?from=<production>&to=d7e (preview in dialog)
    W->>H: PUT …/tags/production {commit: d7e}
    H-->>W: tag moved and logged in tag-events (who, from, to)
    Note over P,H: Next turn of any production thread
    P->>H: GET …/directories?version=production&flatten=true
    H-->>P: AGENTS.md at d7e
```

Restore never rewrites history. It creates a new latest commit whose files match an old
commit, and for agents it keeps `memories/` as it is now by default.

### 3. Concurrent writes: optimistic concurrency and path-level rebase

A person editing `AGENTS.md` and the agent writing memory often start from the same
commit. Neither write is lost.

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent (memory write)
    participant H as Hub API
    actor E as Editor (AGENTS.md)

    Note over A,E: Both read latest = c41
    A->>H: POST commits {memories/…, parent: c41, rebase: true}
    H-->>A: 201 m52 (parent was head, no rebase needed)
    E->>H: POST commits {AGENTS.md, parent: c41}
    H-->>E: 409 Conflict {head_commit_hash: m52}
    Note over E: The UI shows the other change (diff c41..m52)<br/>and offers a rebase if it touched other files
    E->>H: POST commits {AGENTS.md, parent: c41, rebase: true}
    H->>H: Paths changed c41..m52 = {memories/…}<br/>No overlap with {AGENTS.md}
    H-->>E: 201 e63 (rebased onto m52)
    Note over A,E: Had m52 changed AGENTS.md too:<br/>409 {conflicting_paths: [AGENTS.md]} and nothing is written
```

Commits for a repo are serialised with `SELECT … FOR UPDATE` on the repo row, so two
writers can never both win.

### 4. Webhooks: transactional outbox, signed delivery, retries

```mermaid
sequenceDiagram
    autonumber
    participant H as Hub API
    participant DB as Postgres
    participant Wk as Delivery worker
    participant R as Receiver (e.g. playground)
    participant W as Web UI

    H->>DB: INSERT commit … and INSERT webhook_deliveries (same transaction)
    loop every 0.5 s while idle
        Wk->>DB: lease due deliveries (FOR UPDATE SKIP LOCKED)
    end
    Wk->>R: POST context_hub.commit.created.v1<br/>X-Ctxhub-Signature: sha256=HMAC(secret, body)
    alt 2xx or 3xx
        R->>R: verify HMAC over raw body, dedupe on event id
        R-->>Wk: 200
        Wk->>DB: status = succeeded
    else 408, 425, 429, 5xx or network error
        Wk->>DB: attempts += 1, retry after 1s, 5s, 25s (4 attempts in all)
    else other 4xx
        Wk->>DB: status = failed
    end
    W->>R: GET /agent/api/hub-events?after=n (every 2s)
    R-->>W: new events → activity feed and inspector refresh
```

The playground registers its own webhook at startup when `PLAYGROUND_PUBLIC_URL` is
set. Deliveries are at least once; the payload mirrors LangSmith's
(`id`, `type`, `created`, `data.commit{repo_owner, repo_handle, commit_hash,
files_changed, url, …}`).

### 5. CLI: pull, edit locally, push

```mermaid
sequenceDiagram
    autonumber
    actor D as Developer
    participant CLI as ctxhub CLI
    participant H as Hub API

    D->>CLI: ctxhub pull default/assistant ./atlas
    CLI->>H: GET …/directories?flatten=true
    H-->>CLI: files (linked skills inlined under skills/…)
    CLI->>CLI: write files and .ctxhub.json {commit: c41, links}
    D->>D: edit ./atlas/AGENTS.md
    D->>CLI: ctxhub push ./atlas -m "Tighten tone"
    CLI->>CLI: diff against c41 (link mounts and dotfiles are skipped)
    CLI->>H: POST …/commits {changed files, parent_commit: c41}
    alt head moved
        H-->>CLI: 409 → "pull again or push --rebase"
    else
        H-->>CLI: 201 → marker updated to the new commit
    end
```

### 6. The LangSmith SDK against ctxhub

```mermaid
sequenceDiagram
    participant App as Your code (langsmith SDK)
    participant L as ctxhub /langsmith/*
    participant S as ctxhub service layer

    App->>L: Client(api_url=".../langsmith").push_agent("email-assistant", files)
    L->>L: GET /settings, then GET /repos/-/email-assistant → 404, so POST /repos/
    L->>S: create repo, then POST /v1/platform/hub/repos/-/email-assistant/directories/commits
    S-->>L: commit (same storage and rules as the native API)
    L-->>App: URL
    App->>L: pull_agent("email-assistant:production")
    L->>S: resolve the tag and return files, with links as entries
    L-->>App: AgentContext(files=…, commit_hash=…)
```

## Using the SDK

```python
from ctxhub import Client, ConflictError, FileEntry, SkillEntry

hub = Client("http://localhost:8000", actor="ci:release-bot")   # or CTXHUB_API_URL / CTXHUB_API_KEY

hub.push_skill(
    "triage",
    files={"SKILL.md": FileEntry(content="---\nname: triage\ndescription: Sort tickets by urgency.\n---\n# Triage\n...")},
    description="Ticket triage",
)
hub.push_agent(
    "support-bot",
    files={
        "AGENTS.md": FileEntry(content="You are a support agent."),
        "skills/triage": SkillEntry(repo_handle="triage"),     # unpinned: follows triage's latest
    },
    message="Initial support agent",
)
hub.promote("support-bot", "production")                       # production → current latest

ctx = hub.pull("support-bot", version="production")            # linked skills inlined
print(sorted(ctx.files))                                       # ['AGENTS.md', 'skills/triage/SKILL.md']

head = hub.pull_agent("support-bot").commit_hash
hub.write_file("support-bot", "AGENTS.md", "You are a friendly support agent.",
               parent_commit=head, rebase=False, message="Friendlier tone")
try:
    hub.write_file("support-bot", "AGENTS.md", "stale edit", parent_commit=head, rebase=False)
except ConflictError as e:
    print("conflict, latest is", e.head_commit_hash[:8])
```

Other methods: `list_agents` and `list_skills`, `pull_agent` and `pull_skill` (links as
entries), `read_file`, `delete_file`, `list_commits`, `get_commit`, `diff`, `restore`,
`set_tag` and `delete_tag`, `search`, `dependents`, and webhook management.

## Using the CLI

```bash
export CTXHUB_API_URL=http://localhost:8000      # and CTXHUB_API_KEY if the hub requires one
ctxhub ls                                        # agents and skills with heads and environments
ctxhub log default/assistant
ctxhub cat default/assistant:production AGENTS.md
ctxhub pull default/assistant ./atlas            # writes files and a .ctxhub.json marker
$EDITOR ./atlas/AGENTS.md
ctxhub push ./atlas -m "Tighten tone"            # --rebase to rebase onto newer commits
ctxhub diff default/assistant                    # latest vs its parent; or: diff <id> <from> <to>
ctxhub promote default/assistant production      # latest; add a hash to promote an older commit
ctxhub restore default/assistant 3f2a9c1b        # keeps memories/ for agents (--all to include it)
ctxhub search "cite a source"
```

## Using the LangSmith SDK

Point the official client at `/langsmith`. Its Context Hub methods (`push_agent`,
`pull_agent`, `list_agents`, `agent_exists`, `delete_agent` and the skill equivalents)
work unchanged:

```python
from langsmith import Client
from langsmith.schemas import FileEntry

ls = Client(api_url="http://localhost:8000/langsmith", api_key="any-key-in-dev-mode")
ls.push_agent("email-assistant", files={"AGENTS.md": FileEntry(content="You triage email.")})
print(ls.pull_agent("email-assistant").files["AGENTS.md"].content)
```

Verified against `langsmith` 0.16 in [`server/tests/test_langsmith_compat.py`](server/tests/test_langsmith_compat.py).

## HTTP API

The native API is mounted at `/api/v1`; OpenAPI docs are at `http://localhost:8000/docs`.

| Method and path | Purpose |
|---|---|
| `GET /repos?repo_type&query` · `POST /repos` | List and search; create, optionally with initial files |
| `GET` `PATCH` `DELETE /repos/{owner}/{handle}` | Metadata (description, tags, readme, archive) |
| `GET /repos/{o}/{h}/directories?version&flatten&prefix` | Pull a snapshot; `flatten` inlines linked repos |
| `GET /repos/{o}/{h}/files/{path}?version` | Read one file |
| `POST /repos/{o}/{h}/commits` | `{files: {path: entry or null}, parent_commit, message, rebase}`; null deletes |
| `GET /repos/{o}/{h}/commits` · `GET …/commits/{ref}` | History; one commit with its tree listing |
| `GET /repos/{o}/{h}/diff?from&to` | File-level changes with contents |
| `POST /repos/{o}/{h}/restore` | `{commit, keep_prefixes}`; a new commit with an old tree |
| `GET` `PUT` `DELETE /repos/{o}/{h}/tags/{name}` · `GET …/tag-events` | Tags, promotion and the audit log |
| `GET /repos/{o}/{h}/dependents` · `GET /search?q` | Who links to a repo; content search |
| `/webhooks` (CRUD), `…/ping`, `…/roll-secret`, `…/deliveries` | Webhooks and the delivery log |

Send `X-API-Key` (or `Authorization: Bearer`) when `CTXHUB_API_KEYS` is set. Send
`X-Ctxhub-Actor` to name the commit author.

## Configuration

| Variable | Default | Used by |
|---|---|---|
| `DATABASE_URL` | `postgresql://ctxhub:ctxhub@localhost:5432/ctxhub` | hub, both playgrounds |
| `CTXHUB_API_KEYS` | empty (open dev mode) | hub: `name:key,name2:key2` |
| `CTXHUB_PUBLIC_URL` | `http://localhost:5173` | hub: base URL of the web UI, for links in webhooks and API responses |
| `CTXHUB_ENVIRONMENTS` | `staging,production` | hub |
| `CTXHUB_DEFAULT_OWNER` | `default` | hub |
| `CTXHUB_API_URL`, `CTXHUB_API_KEY` | `http://localhost:8000` | SDK, CLI, both playgrounds |
| `PLAYGROUND_LLM` | `auto` | `auto`, `claude` or `scripted` |
| `PLAYGROUND_MODEL`, `PLAYGROUND_EFFORT` | `claude-opus-5-5`, `medium` | playground |
| `PLAYGROUND_PUBLIC_URL` | unset | playground: where the hub can reach it, to register the webhook |
| `PLAYGROUND_DEFAULT_AGENT` | `default/assistant` | playground (seeded when missing; `PLAYGROUND_SEED=false` to skip) |
| `ANTHROPIC_API_KEY` | unset | both playgrounds (or sign in with `ant auth login`) |
| `DEEPAGENT_LLM`, `DEEPAGENT_MODEL`, `DEEPAGENT_EFFORT` | `auto`, `claude-opus-5-5`, `medium` | Deep Agent |
| `DEEPAGENT_FALLBACK_MODEL` | `claude-opus-4-8` | Deep Agent: model used when the main one is overloaded or unavailable; empty turns it off |
| `DEEPAGENT_PUBLIC_URL` | unset | Deep Agent: where the hub can reach it, to register the webhook |
| `DEEPAGENT_RECURSION_LIMIT`, `DEEPAGENT_MAX_TOKENS` | `150`, `64000` | Deep Agent: LangGraph step limit per turn, output tokens per model call |
| `DEEPAGENT_MEMORY_INLINE_BYTES` | `24000` | Deep Agent: memory loaded into the prompt; the rest stays readable as files |
| `DEEPAGENT_DEFAULT_AGENT`, `DEEPAGENT_SEED` | `default/assistant`, `true` | Deep Agent (hub URL, key and database fall back to `CTXHUB_API_URL`, `CTXHUB_API_KEY` and `DATABASE_URL`) |

## Tests

```bash
make test     # 49 Python tests against a real Postgres (creates ctxhub_test if missing)
make lint     # ruff + TypeScript type check
```

* **Server**: CRUD, concurrency and rebase, links (pinned, unpinned, cycles), tags and
  promotion, diff, restore, search, auth, and webhook signing, retry and give-up
  against a local receiver. It also runs the real `langsmith` SDK against a live server.
* **SDK and CLI**: a pull → edit → push round trip including conflicts and `--rebase`.
* **Playground**: memory written as agent commits and recalled in a new thread,
  production threads, `tools.json`, the SSE API, the webhook receiver, and the Claude
  adapter (tool loop, retries on invalid tool input, refusals, fallback echo rules)
  driven by a fake Anthropic client.
* **Deep Agent**: the hub filesystem backends (ls, glob, grep, read-only mounts, edits
  and deletes as commits, concurrent rebase), memory written and recalled across
  threads through real LangGraph checkpoints, plans and subagent delegation, scratch
  files that never reach the hub, production pinning, per-turn reload of memory and
  skills, `tools.json`, linked agents as subagents, failures and the recursion limit,
  the Claude model configuration, and the SSE API.

The UI was checked end to end in a real browser, against locally run processes and
against the Docker Compose stack, with [`web/e2e/journey.cjs`](web/e2e/journey.cjs) and,
for the Deep Agent runtime, [`web/e2e/deepagent.cjs`](web/e2e/deepagent.cjs).
The journey covers chat, memory commits, recall in a new thread, forget, hub editing,
a conflict, promotion, a production thread and webhooks, and fails on any browser
console error. The screenshots in [`docs/screenshots`](docs/screenshots) come from
that run, plus [`web/e2e/screenshots.cjs`](web/e2e/screenshots.cjs) for the hub list,
file view, environments and webhooks pages. To repeat it on a fresh stack:

```bash
WEB_URL=http://localhost:8080 node web/e2e/journey.cjs /tmp/shots     # needs Playwright + Chromium
WEB_URL=http://localhost:8080 node web/e2e/screenshots.cjs /tmp/shots # right after the journey, same stack
WEB_URL=http://localhost:8080 node web/e2e/deepagent.cjs /tmp/shots   # on another fresh stack
```

## Project layout

```
server/      FastAPI hub: api.py (native), compat.py (LangSmith), service.py, webhooks.py, migrations/
sdk/         ctxhub Python client and CLI
playground/  agent loop (agent.py), context resolution, tools, Claude and scripted models, thread store
deepagent/   Deep Agent runtime: hub filesystem backends, graph per turn, LangGraph checkpoints, offline model
web/         React app: pages/ (hub, repo tabs, playground, webhooks), components/, api/
docs/        PRD with assumptions, screenshots
docker/      Python image for the hub and both playgrounds
```

## Limitations

This is an MVP. Each item below is recorded as an assumption in the PRD.

* Single tenant, with optional static API keys. There's no RBAC yet, so an agent's key
  could write outside `memories/`.
* Text files only (1 MiB per file, 2,000 entries per commit), and linear history with
  no branches.
* Search is substring matching, not full text or semantic.
