# PRD — ctxhub: an open, self-hostable Context Hub

| | |
|---|---|
| **Status** | MVP implemented (this repository) |
| **Owner** | Platform / Agent infrastructure |
| **Last updated** | 2026-12-08 |
| **Stack** | Python 3.11+ (FastAPI, psycopg 3), PostgreSQL 16, React 19 + Vite + TypeScript |

---

## 1. Summary

**ctxhub** is an open-source, self-hostable alternative to the
[LangSmith Context Hub](https://docs.langchain.com/langsmith/use-the-context-hub):
a Git-like, versioned store for the *non-code* parts of AI agents (instructions,
skills, tool configuration and durable memory). Teams push contexts from CI or a
web editor, promote specific commits to environments (`staging`, `production`),
and agent runtimes pull the right version at run time, so agent behaviour changes
without a redeploy.

The repository ships five deliverables:

1. **Hub server**: REST API on PostgreSQL with content-addressed commits, tags and
   environments, linked repos, diff and restore, search, and signed commit webhooks.
   A **LangSmith-compatible API subset** lets the official `langsmith` SDK's
   `push_agent` / `pull_agent` / `list_agents` / `delete_agent` (and the skill
   equivalents) work against ctxhub unchanged.
2. **Python SDK and CLI** (`ctxhub`): push, pull, list, delete, tag, promote, diff,
   restore, and pull to local disk.
3. **Playground agent**: a reference agent runtime that loads its instructions and
   skills from the hub and **persists what it learns back into the hub** as
   commits (`memories/…`).
4. **Deep Agent playground**: an alternative runtime built on LangChain Deep Agents
   (`deepagents` on LangGraph) that mounts the same hub repo as the agent's
   filesystem, with `/memories/` writes committed to the hub.
5. **Web UI**: an agent chat UI with a switch between the two runtimes, plus a
   context browser and editor (file tree, Markdown preview, editor, history, diff,
   promote, tag, restore, webhooks).

---

## 2. Background: what LangSmith Context Hub is

Researched from LangChain docs (`use-the-context-hub`, `context-engineering-concepts`,
`manage-contexts-sdk`, `context-hub-webhooks`, `managed-deep-agents-context-hub`)
and the `langsmith` 0.16.x Python SDK source:

| Concept | LangSmith Context Hub behaviour |
|---|---|
| **Context** | A versioned bundle of agent instructions and tools, either an **agent** or a **skill** repo. |
| **Agent repo** | `AGENTS.md` (system prompt and operating instructions), optional `tools.json`, and linked `agents/*` or `skills/*` entries. |
| **Skill repo** | `SKILL.md` at the root (YAML frontmatter with `name` and `description`) plus optional references, templates and schemas. |
| **Entries** | A commit's `files` map holds `file` (inline content), `agent` (link to an agent repo) or `skill` (link to a skill repo) entries. Unpinned links follow the target's latest commit. |
| **Commits** | Every change creates an immutable commit. A push takes `parent_commit` (8–64 char hash prefix) for optimistic concurrency and returns 409 on mismatch. `None` deletes a path. |
| **Identifiers** | `name`, `owner/name`, `owner/name:version`, where version is a commit hash or a tag. |
| **Environments** | Two environment tags, `staging` and `production`. Promotion moves the tag; it never creates a revert commit. Free-form tags can also be attached. |
| **SDK** | `push_agent`, `pull_agent`, `push_skill`, `pull_skill`, `list_agents`, `list_skills`, `delete_agent`, `delete_skill`, `agent_exists`, `skill_exists`. Pull returns `AgentContext` / `SkillContext` (`commit_id`, `commit_hash`, `files`). |
| **Webhooks** | Workspace-wide `context_hub.commit.created.v1` events. HMAC-SHA256 `X-LangSmith-Signature: sha256=<hex>`, up to 4 attempts, retried on 408/425/429/5xx, with a `files_changed` list. No per-repo filtering. |
| **Durable memory** | Managed Deep Agents mount writable memory under `/memories/agent/`, `/memories/assistant/` and `/memories/user/` in the same Context Hub repo; deploys never overwrite memory. |
| **Hub vs. store** | The Hub holds long-term, versioned context. A separate "store backend" holds runtime state (threads, per-session data). |
| **Gaps (documented)** | SaaS-only (Managed Deep Agents memory is US Cloud only). "*Context Hub does not provide a file comparison view or an action to restore a prior version as the latest commit.*" Only two environments. Webhooks can't filter. |

---

## 3. Problem statement

Agent behaviour is increasingly defined by text (instructions, skills, memories)
that changes faster than code and is often edited by non-engineers. Teams need:

* **Versioning and auditability** of that text, with the rigour of Git.
* **Safe rollout**: pin production to a reviewed commit while iterating on `latest`.
* **Composability**: one skill reused by many agents without copy-paste.
* **A writable long-term memory** that an agent can grow over time and that humans
  can inspect, correct and roll back.
* **Self-hosting**: context often contains proprietary procedures and customer
  data that can't leave the company's infrastructure.

LangSmith Context Hub solves most of this as a hosted product. ctxhub makes the
same workflow available open source, on plain PostgreSQL, and fills the
documented gaps (diff, restore, configurable environments, filtered webhooks).

---

## 4. Goals and non-goals

### Goals (MVP)
* **G1**: Feature parity with LangSmith Context Hub's core: agent and skill repos,
  immutable commits, file and link entries, tags and environment promotion,
  push/pull/list/delete SDK, identifier grammar, commit webhooks.
* **G2**: **Drop-in compatibility** for the `langsmith` SDK's Context Hub methods
  (point `api_url` at ctxhub).
* **G3**: A reference agent that persists its long-term memory in the hub, with
  every memory change a reviewable, revertible commit.
* **G4**: A web UI where a human can browse, edit, diff, tag, promote and restore
  contexts, and chat with the agent while watching its context change.
* **G5**: Runs locally with one command (`docker compose up`) or without Docker,
  and without any LLM API key.

### Non-goals (MVP)
* Single-template **prompts** (the older LangChain Prompt Hub).
* Multi-tenant SaaS: organisations, RBAC, SSO, billing.
* Branches, merges and pull-request style review.
* Binary files, large-file storage, semantic or embedding search.
* Real-time collaborative editing.
* A general-purpose agent framework. The playground agent is a reference
  implementation, not a product.

---

## 5. Personas

| Persona | Needs |
|---|---|
| **Agent developer** | Push contexts from CI, pin versions in code, pull to disk for coding agents. |
| **Context engineer / domain expert** | Edit instructions and skills in a browser, see history and diffs, promote when ready. |
| **Agent runtime** (machine) | Low-latency pull by tag, write memory concurrently without clobbering human edits. |
| **Platform / ops** | Self-host on Postgres, audit who changed what, react to changes via webhooks. |

---

## 6. Core concepts and data model

```
owner/handle  (repo: agent | skill)
   ├── commits (immutable, linear history, seq 1..n)
   │     └── tree: path → entry
   │            file  → blob (sha256, deduplicated, UTF-8 text)
   │            skill → link {owner, handle, commit_hash?}   (unpinned = follow latest)
   │            agent → link {owner, handle, commit_hash?}
   ├── tags: name → commit       (environments: staging, production are tags with promotion semantics)
   └── tag_events (audit log of every tag move)
webhooks → webhook_deliveries (transactional outbox)
```

* **Commit hash**: SHA-256 hex over canonical JSON of `{parent, tree, message,
  author, timestamp}`. Any unique prefix of 4 or more characters resolves.
* **Snapshot storage**: every commit stores its full tree (path → blob pointer);
  blobs are deduplicated by content hash. Reads are a single indexed query.
* **Version resolution** (`:version` or `version=`): `latest` or empty → HEAD,
  then tag name, then commit-hash prefix.
* **Link resolution**: pinned links resolve to their commit. Unpinned links
  resolve to the target's HEAD *at read time*, so a skill update reaches every
  agent that links to it. `flatten=true` inlines linked repos' files under the
  link path (`skills/research/SKILL.md`), with cycle detection and a depth limit of 5.
* **Repo layout conventions** (advisory; the server stores any text files):

| Path | Meaning |
|---|---|
| `AGENTS.md` | Agent system prompt and operating instructions |
| `SKILL.md` | Skill instructions; YAML frontmatter `name`, `description` |
| `tools.json` | Tool configuration consumed by the runtime (`{"tools":[{"name":…,"enabled":true}]}`) |
| `skills/<name>` | Link entry to a skill repo |
| `agents/<name>` | Link entry to a sub-agent repo |
| `memories/**` | Durable memory written by the agent at run time |

---

## 7. Functional requirements

Priority: **P0** = MVP must-have, **P1** = in MVP if cheap, **P2** = later.

### 7.1 Repositories
| ID | Requirement | P |
|---|---|---|
| R1 | Create an agent or skill repo with `owner`, `handle` (`^[a-z][a-z0-9-_]*$`), description, readme, tags, visibility, and optional initial files. | P0 |
| R2 | List repos, filtered by type, query (handle, owner, description, tags), archived and public, with pagination. Each row shows HEAD, commit count and environment tags. | P0 |
| R3 | Get, patch (metadata, archive) and hard-delete a repo. | P0 |
| R4 | "Used by": list the repos whose HEAD links to a given repo. | P1 |

### 7.2 Commits and files
| ID | Requirement | P |
|---|---|---|
| C1 | Create a commit from a **patch** `files: {path: Entry or null}` over HEAD (null deletes a path), with message and author. | P0 |
| C2 | Optimistic concurrency: `parent_commit` must equal HEAD or the server returns **409** with the current HEAD. | P0 |
| C3 | Opt-in **path-level rebase** (`rebase: true`): if HEAD moved but no commit since `parent_commit` touched the paths in this patch, apply on top of HEAD. Otherwise return 409 listing the conflicting paths. This lets an agent write memories while a human edits `AGENTS.md`. | P0 |
| C4 | Validation: relative POSIX paths, no `..`, no file nested under a link path, UTF-8 text at most 1 MiB per file, at most 2,000 entries per tree. Link targets must exist with the matching type. | P0 |
| C5 | A no-op commit (tree unchanged) returns the current HEAD with `created: false`. | P0 |
| C6 | Commit history (newest first, paginated), each with tags, author and `files_changed`. | P0 |
| C7 | Pull a directory at any version, optionally flattened and filtered by path prefix. | P0 |
| C8 | Read a single file at any version. | P0 |
| C9 | **Diff** between any two commits (added, modified or removed, with old and new content). | P0 |
| C10 | **Restore** a past commit as a new HEAD commit, optionally keeping current paths under given prefixes (default for agents: keep `memories/`). | P0 |
| C11 | Content search across HEAD files of all repos. | P1 |

### 7.3 Tags and environments
| ID | Requirement | P |
|---|---|---|
| T1 | Set, move or delete free-form tags (`^[a-z][a-z0-9._-]{0,63}$`). `latest` is reserved and virtual. | P0 |
| T2 | Environment tags (configurable, default `staging,production`) are promoted through the same API and shown prominently in the UI. | P0 |
| T3 | Every tag move is recorded in an audit log (`tag_events`). | P0 |

### 7.4 Webhooks
| ID | Requirement | P |
|---|---|---|
| W1 | CRUD webhooks with URL, custom headers and an optional **repo filter**. The signing secret is generated by the server and can be rolled. | P0 |
| W2 | On every commit, enqueue a `context_hub.commit.created.v1` event (envelope compatible with LangSmith's) in the **same transaction** (outbox). | P0 |
| W3 | Background delivery: JSON POST, `X-Ctxhub-Signature: sha256=<hmac>` over the raw body, 20 s timeout, up to 4 attempts with backoff, retrying transport errors, 408, 425, 429 and 5xx. The event `id` is stable across retries. | P0 |
| W4 | Delivery log per webhook (status, attempts, last status code and error). | P1 |

### 7.5 API compatibility
| ID | Requirement | P |
|---|---|---|
| A1 | Native REST API under `/api/v1`, documented with OpenAPI at `/docs`. | P0 |
| A2 | LangSmith-compatible subset under `/langsmith`: `GET /settings`, `GET|POST|PATCH /repos…`, `GET|DELETE /v1/platform/hub/repos/{owner}/{name}/directories`, `POST …/directories/commits`. Verified with the real `langsmith` SDK. | P0 |
| A3 | Auth: optional API keys (`CTXHUB_API_KEYS=name:key,…`) via `X-API-Key` or `Authorization: Bearer`. Disabled in dev mode. Commit author is the key name or the `X-Ctxhub-Actor` header. | P0 |

### 7.6 SDK and CLI
| ID | Requirement | P |
|---|---|---|
| S1 | Python `Client` mirroring LangSmith method names (`push_agent`, `pull_agent`, `push_skill`, `pull_skill`, `list_agents`, `list_skills`, `delete_*`, `*_exists`) plus `pull` (flatten), `list_commits`, `diff`, `set_tag`, `promote`, `restore`, `write_file`, `delete_file`, `search`, and webhooks. | P0 |
| S2 | CLI: `ctxhub ls | pull | push | log | cat | diff | tag | promote | restore`. `pull` writes a directory with linked repos materialised. `push` syncs a directory, deleting removed files. | P0 |
| S3 | Async client. | P2 |

### 7.7 Playground agent (reference runtime)
| ID | Requirement | P |
|---|---|---|
| P1 | For each turn, resolve the agent's **instructions and skills at the selected version** (`latest`, `staging`, `production` or a hash) and its **memories at `latest`**. | P0 |
| P2 | Build the system prompt from `AGENTS.md`, a skills index (frontmatter `name` and `description`, progressive disclosure through `load_skill`), memory contents and runtime info. | P0 |
| P3 | Tools: `memory_list`, `memory_read`, `memory_write`, `memory_append`, `memory_delete` (confined to `memories/`, each write a hub commit authored `agent:<handle>`, using rebase), `load_skill`, `get_current_time`. `tools.json` enables or disables tools. | P0 |
| P4 | LLM: Claude through the official `anthropic` SDK (default `claude-opus-5-5`, adaptive thinking, streaming, eager tool-input streaming, server-side refusal fallback). A deterministic **scripted** model is used when no credentials are configured. | P0 |
| P5 | Conversation threads live in the playground's own Postgres schema (the "store backend"), not in the hub. | P0 |
| P6 | Stream turn events to the UI over SSE: `context`, `text_delta`, `tool_call`, `tool_result`, `message`, `error`, `done`. | P0 |
| P7 | Seed demo contexts (one agent linking two skills, promoted to staging and production). | P0 |
| P8 | Receive hub webhooks (signature verified, deduplicated by event `id`), show a live "hub activity" feed, and refresh the context inspector when the agent or one of its skills changes. | P1 |

### 7.8 Deep Agent playground (alternative runtime)
| ID | Requirement | P |
|---|---|---|
| D1 | A second runtime built with `create_deep_agent` (`deepagents` 0.7) that serves the **same HTTP and SSE API** as the classic playground (P5–P8), on its own port, with its threads in its own `deepagent` schema. | P1 |
| D2 | Context is resolved per turn exactly as in P1. The hub repo is **mounted into the agent's virtual filesystem**: `/memories/` maps to `memories/` at `latest` (read-write, each `write_file` / `edit_file` / `delete` one commit authored `agent:<handle>` with rebase and one retry on conflict), `/skills/<name>/` to the linked skills at the thread's version (read-only), and every other path to per-thread scratch state that is never committed. | P1 |
| D3 | Memory files are loaded into the prompt (deepagents memory middleware, AGENTS.md-style), re-read **every turn** so hub edits apply immediately. Files over a byte budget stay readable with `read_file`. Skills are listed with progressive disclosure (deepagents skills middleware), also re-read every turn. | P1 |
| D4 | Planning with `write_todos` and delegation with `task`: the built-in `general-purpose` subagent, plus one named subagent per **linked agent repo** (its `AGENTS.md` is the prompt). The UI labels subagent tool calls and shows the current plan. | P1 |
| D5 | `tools.json` keeps its meaning: memory write tools disabled → `/memories/` read-only; `load_skill` disabled → no `/skills/` mount; `get_current_time` toggles that tool. | P1 |
| D6 | LangGraph state (messages, scratch files, todos) is checkpointed in Postgres (`PostgresSaver`) per thread, and deleted with the thread. | P1 |
| D7 | Claude through `langchain-anthropic` (default `claude-opus-5-5`, adaptive thinking, streaming) with a client-side fallback model on overload or unavailability; a deterministic scripted chat model drives the real graph without credentials. | P1 |

### 7.9 Web UI
| ID | Requirement | P |
|---|---|---|
| U1 | **Hub home**: list and search contexts by type, create agent or skill, content search. | P0 |
| U2 | **Context view**: environments panel, commit history, file tree (links navigate to the target repo), Markdown preview, CodeMirror editor (save creates a commit, conflicts surfaced), diff against the parent or any commit, promote, tag, restore, delete. | P0 |
| U3 | **Playground**: agent and version selector, threads, streaming chat with tool-call cards linking to the commits they created, context inspector (resolved commits, skills, memories, tools), hub activity feed. | P0 |
| U5 | **Runtime switch** (Classic / Deep Agent, kept in the URL). For the deep agent: filesystem mounts, subagents and the current plan in the inspector, subagent badges on tool cards, todo lists on `write_todos` cards, and a hint when the service is not running. | P1 |
| U4 | **Webhooks** settings page with delivery log. | P1 |

---

## 8. Non-functional requirements

| Area | Target (MVP) |
|---|---|
| Pull latency | p95 < 50 ms for a 50-file repo on local Postgres (single indexed query per commit) |
| Consistency | Commits are serialised per repo (`SELECT … FOR UPDATE` on the repo row). Webhook outbox rows are written in the same transaction. |
| Durability | Postgres is the only state. Server processes are stateless and horizontally scalable; delivery workers use `FOR UPDATE SKIP LOCKED`. |
| Security | API keys are compared in constant time. HMAC-signed webhooks. Path validation (no traversal). Agent memory writes are confined to `memories/`. Content is treated as data and never executed by the hub. |
| Limits | 1 MiB per file, 2,000 entries per tree, link depth 5 |
| Operability | `/healthz`, structured logs, migrations applied at startup under an advisory lock |

---

## 9. Architecture

```
 ┌───────────┐  /api/v1  ┌────────────────────┐        ┌────────────┐
 │  Web UI   │──────────▶│  ctxhub server     │──SQL──▶│ PostgreSQL │
 │ (React)   │           │  FastAPI           │        │  ctxhub    │
 │           │  /agent   │  + webhook worker  │        │  schema    │
 │           │──────┐    └────────▲──────┬────┘        │            │
 └───────────┘      │             │ SDK  │ webhooks    │ playground │
                    ▼             │      ▼             │  schema    │
               ┌──────────────────┴─────────────┐      │ (threads)  │
               │ playground agent (FastAPI)     │─SQL─▶│            │
               │  agent loop · tools · store    │      │ deepagent  │
               └──────────┬─────────────────────┘      │  schema    │
                          │ anthropic SDK (optional)   │ (threads + │
                          ▼                            │ checkpoints│
                     Claude API                        └─────▲──────┘
                          ▲                                  │
                          │ langchain-anthropic (optional)   │
               ┌──────────┴─────────────────────┐            │
 Web UI ──────▶│ deep agent playground (FastAPI)│────SQL─────┘
 /deepagent    │  deepagents graph per turn ·   │──SDK──▶ ctxhub server
               │  hub filesystem backends       │
               └────────────────────────────────┘
```

Sequence diagrams for the main flows are in the [README](../README.md#how-it-works).

---

## 10. Assumptions

These were decided without stakeholder input. Each is recorded so it can be
revisited.

| # | Assumption | Rationale / consequence |
|---|---|---|
| **A1** | "LangChain context hub" means **LangSmith Context Hub** (launched May 2026: agent and skill repos), not the older LangChain *Prompt* Hub. | Prompts (single templates) are out of scope. |
| **A2** | **Single-tenant, self-hosted** MVP. `owner` is a namespace string, like a LangSmith workspace handle. `owner = "-"` or an omitted owner maps to `CTXHUB_DEFAULT_OWNER` (default `default`). | No orgs or RBAC. Anyone with an API key has full access. |
| **A3** | Auth is **optional static API keys** from env. With no keys configured the server runs in open dev mode. `X-Ctxhub-Actor` is trusted for commit attribution. | Fine on a trusted network; production needs SSO and RBAC (P2). |
| **A4** | Contexts are **UTF-8 text only**, at most 1 MiB per file and 2,000 entries per tree. | Matches instructions, skills, JSON and memories. Binary assets are out of scope. |
| **A5** | History is **linear per repo** (no branches). Concurrency uses `parent_commit` plus opt-in path-level rebase. | Covers "human edits instructions while agent writes memory" without merge UIs. |
| **A6** | Commit identity is **SHA-256 over canonical JSON** (64 hex). Short prefixes (4 or more characters) are accepted everywhere. LangSmith-style UUID `commit_id`s are also exposed. | Familiar Git-like UX; compatible with the SDK's 8–64 char `parent_commit` rule. |
| **A7** | **Unpinned links resolve at read time** to the target's HEAD instead of writing propagation commits into parent repos. | Same observable effect as LangSmith's "propagates updates to parent repos" with simpler storage. A pinned link (`commit_hash`) gives reproducibility. |
| **A8** | Environments are **tags with promotion semantics**, configurable (`CTXHUB_ENVIRONMENTS`, default `staging,production`). `latest` is virtual HEAD and can't be set. | Superset of LangSmith's fixed two environments. |
| **A9** | **Durable memory lives in the agent's own repo under `memories/`**, mirroring Managed Deep Agents' `/memories/` mounts. Each memory change is a commit authored `agent:<handle>`. | Memories are versioned, diffable and revertible in the same UI. |
| **A10** | The agent reads **instructions and skills at the selected version** but **memories always at `latest`**. "Restore" defaults to keeping `memories/` for agent repos. | Promoting or rolling back instructions never rolls back what the agent has learned. |
| **A11** | **Conversation threads are runtime state** and live in the playground's own Postgres schema, not in the hub. | Mirrors LangSmith's "Context Hub vs. store backend" split. |
| **A12** | The LLM is **Claude through the official Anthropic SDK** (default `claude-opus-5-5`). Without credentials the playground uses a **deterministic scripted model** that drives the same tool loop. | The demo, tests and CI run with no API key. The model is configurable through `PLAYGROUND_MODEL`. |
| **A13** | `tools.json` is **runtime-defined**: the hub stores it as opaque text. The playground interprets `{"tools":[{"name","enabled"}]}` to enable built-in tools. | The hub stays runtime-agnostic. |
| **A14** | Skills use **progressive disclosure**: only frontmatter `name` and `description` are in the system prompt, and the agent calls `load_skill` for the full text. | Matches how LangChain's Deep Agents use `SKILL.md`. |
| **A15** | Webhooks deliver **at least once** (receivers dedupe on event `id`). `http://` URLs are allowed (local dev). The signature header is `X-Ctxhub-Signature` (same format as `X-LangSmith-Signature`). Webhooks can be workspace-wide or filtered to one repo. | Same envelope shape as LangSmith so consumers port easily. |
| **A16** | The **LangSmith compatibility layer** covers only what the `langsmith` Python SDK's Context Hub methods call (verified against `langsmith` 0.16.x). Stats fields (likes, downloads, views) are returned as 0. | Enables migration in both directions; prompt endpoints are not implemented. |
| **A17** | Search is **substring (ILIKE)** over metadata and HEAD file contents. | Adequate at MVP scale. Full-text or vector search is P2. |
| **A18** | Repo delete is a **hard delete** (as in LangSmith); archive is the soft option. Links pointing at a deleted repo resolve to an error entry rather than failing the whole pull. | Predictable and recoverable for dependents. |
| **A19** | Deployment target is **docker compose** (Postgres, server, both playgrounds, web) for local and demo use. A non-Docker path (local Postgres, `uv`, `npm`) is also documented. | No Kubernetes or Helm in MVP. |
| **A20** | The UI is an internal tool for desktop browsers. No SSR, i18n or mobile layout. | Keeps the frontend small. |
| **A21** | "Playground based on LangChain deepagent" means a **second, alternative runtime** built on the open-source `deepagents` package (not LangSmith's hosted Managed Deep Agents), kept **beside** the classic one. Both serve the same API, so the UI switches between them and either can be removed. | The classic runtime stays the reference with no LangChain dependency. `deepagents` is pinned below 0.8 because its backend protocol is still changing. |
| **A22** | The deep agent reaches its context **as files**: hub-backed `BackendProtocol` implementations mounted with `CompositeBackend`, rather than the classic `memory_*` tools. Memory writes stay confined to `memories/` because the backend only ever writes paths under that mount. | Matches how deep agents are meant to work (`/memories/` mounts). The commit model, attribution and rebase rules are unchanged. |
| **A23** | The graph is **rebuilt every turn**, and the stock memory and skills middleware caches are bypassed (they cache per thread). | Hub edits and promotions take effect on the next message, as in the classic runtime. Rebuilding is cheap next to a model call. |
| **A24** | **Linked agent repos become subagents**: an agent entry in an agent repo (for example `agents/researcher → default/researcher`) becomes a named `task` subagent with that repo's `AGENTS.md` as its prompt. Subagents share the parent's filesystem, including `/memories/`. | Gives linked agents a meaning without a new hub concept. Per-subagent memory scoping is future work. |
| **A25** | Scratch files (paths outside the mounts) and todos live in the **LangGraph checkpoint**, which is runtime state like threads (A11). The UI transcript is still saved in the thread store, so both runtimes list threads the same way. | Scratch work never pollutes the hub. Promoting a scratch file means writing it under `/memories/`. |
| **A26** | `langchain-anthropic` has no server-side fallback support, so the deep agent's **fallback is client-side** (`ModelFallbackMiddleware`, default `claude-opus-4-8`, on by default, `DEEPAGENT_FALLBACK_MODEL=` turns it off). Refusals surface as an error message in the chat. | Keeps the deep agent on the standard LangChain path while matching the classic runtime's resilience. |

---

## 11. Success metrics (for a real rollout)

* Time from "edit instructions" to "production agent uses it": under 1 minute, no deploy.
* 100% of memory writes attributable (author, commit, diff) and revertible.
* Zero lost writes under concurrent human and agent edits (409 or rebase, never silent overwrite).
* `langsmith` SDK Context Hub calls work against ctxhub by changing `api_url` only.

## 12. MVP acceptance criteria

1. `docker compose up` (or the documented local commands) starts every component.
   The seeded `default/assistant` agent appears in the hub with two linked skills
   and `staging` and `production` tags.
2. In the playground, "remember that I prefer short answers" creates a commit in
   `default/assistant` under `memories/`, visible in the hub history with a diff.
   A new thread recalls the preference.
3. Editing `AGENTS.md` in the hub and promoting it to `production` changes the
   agent's behaviour on the next turn when the playground targets `production`.
4. Concurrent edit test: an agent memory write and a human `AGENTS.md` edit from
   the same parent both succeed (rebase). Two edits to the same path produce a 409.
5. `langsmith.Client(api_url=…/langsmith).push_agent(…)`, then `pull_agent(…)`,
   round-trips files against ctxhub.
6. A webhook receiver gets a correctly signed `context_hub.commit.created.v1` event
   for each commit.
7. The automated test suites (server, SDK, playground, deep agent) pass.
8. With the Deep Agent runtime selected, "remember that I prefer short answers"
   creates the same kind of `memories/` commit, the classic runtime then recalls it,
   and "plan … and delegate …" shows a todo list and a subagent's tool calls.

## 13. Future work (P2)

Branches and review requests · Deep Agent: per-subagent memory scopes, human-in-the-loop
approval on memory writes (deepagents `interrupt_on`), sandboxed code execution ·
RBAC, SSO and per-key path scopes (for example,
agent keys limited to writing `memories/`) · sandbox read-only mounts (FUSE or
sync daemon) · TypeScript SDK · async Python client · semantic search ·
per-user memory namespaces with access rules (`memories/user/<id>`) · import and
export from LangSmith · retention and compaction of memory history.
