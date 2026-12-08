export type RepoType = "agent" | "skill";

export interface Ref {
  name: string;
  commit_hash: string;
  is_environment: boolean;
  updated_at?: string;
  updated_by?: string;
}

export interface HeadInfo {
  commit_hash: string;
  short_hash: string;
  created_at: string;
  message: string;
  created_by: string;
}

export interface Repo {
  id: string;
  owner: string;
  handle: string;
  repo_handle: string;
  full_name: string;
  repo_type: RepoType;
  description: string;
  readme: string;
  tags: string[];
  is_public: boolean;
  is_archived: boolean;
  num_commits: number;
  created_at: string;
  updated_at: string;
  head: HeadInfo | null;
  refs: Ref[];
}

export interface FileChange {
  path: string;
  action: "added" | "modified" | "removed";
}

export interface Commit {
  id: string;
  commit_hash: string;
  short_hash: string;
  parent_commit_hash: string | null;
  seq: number;
  message: string;
  created_by: string;
  created_at: string;
  files_changed: FileChange[];
  tags: string[];
}

export interface LinkInfo {
  type: "agent" | "skill";
  owner: string;
  repo_handle: string;
  pinned: boolean;
  commit_hash: string | null;
  commit_id: string | null;
  error: string | null;
}

export type TreeItem =
  | { path: string; type: "file"; sha256: string; size: number }
  | ({ path: string } & LinkInfo);

export type DirectoryEntry = { type: "file"; content: string } | LinkInfo;

export interface Directory {
  owner: string;
  repo_handle: string;
  repo_type: RepoType;
  commit_id: string;
  commit_hash: string;
  files: Record<string, DirectoryEntry>;
}

export type DiffSide =
  | { type: "file"; content: string; sha256: string }
  | { type: "agent" | "skill"; owner: string; repo_handle: string; commit_hash: string | null }
  | null;

export interface DiffChange {
  path: string;
  action: "added" | "modified" | "removed";
  old: DiffSide;
  new: DiffSide;
}

export interface Diff {
  from: Commit | null;
  to: Commit;
  changes: DiffChange[];
}

export interface TagEvent {
  id: number;
  name: string;
  actor: string;
  created_at: string;
  from_commit_hash: string | null;
  to_commit_hash: string | null;
}

export interface Dependent {
  owner: string;
  handle: string;
  repo_type: RepoType;
  path: string;
  pinned_commit_hash: string | null;
}

export interface SearchResult {
  owner: string;
  handle: string;
  repo_type: RepoType;
  path: string;
  matches: { line: number; text: string }[];
}

export interface HubInfo {
  name: string;
  version: string;
  default_owner: string;
  environments: string[];
  auth_enabled: boolean;
  public_url: string;
  limits: { max_file_bytes: number; max_tree_entries: number };
}

export interface Webhook {
  id: string;
  url: string;
  description: string;
  repo_filter: string | null;
  header_names: string[];
  headers: Record<string, string> | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  secret: string | null;
  secret_preview: string;
}

export interface Delivery {
  id: string;
  event_id: string;
  event_type: string;
  status: "pending" | "succeeded" | "failed";
  attempts: number;
  last_status_code: number | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
  next_attempt_at: string | null;
}

/** Entry payload for commits: a file, a link, or null to delete. */
export type EntryIn =
  | { type?: "file"; content: string }
  | { type: "agent" | "skill"; repo_handle: string; owner?: string; commit_hash?: string }
  | null;

export interface CommitResult {
  commit: Commit;
  created: boolean;
  rebased: boolean;
  url: string;
}

// ---------------------------------------------------------------- playground

export interface SkillSummary {
  name: string;
  description: string;
  mount: string;
  repo: string;
  commit_hash: string | null;
  pinned: boolean;
  error: string | null;
  /** Deep agent only: where the skill's SKILL.md appears in the agent's filesystem. */
  path?: string;
}

/** Which playground service a thread lives in (each has its own threads and checkpoints). */
export type Runtime = "classic" | "deepagent";

/** A directory the deep agent sees, and what backs it. */
export interface Mount {
  path: string;
  source: string;
  access: string;
}

export interface Todo {
  content: string;
  status: "pending" | "in_progress" | "completed";
}

export interface ContextEvent {
  type: "context";
  agent: string;
  requested_version: string;
  instructions_commit: string;
  memory_commit: string;
  agents_md: string;
  skills: SkillSummary[];
  subagents: { path: string; repo: string; commit_hash: string | null; error: string | null }[];
  memories: Record<string, string>;
  tools: string[];
  tools_config_error: string | null;
  other_files: string[];
  // deep agent only
  runtime?: Runtime;
  filesystem?: Mount[];
  subagent_names?: string[];
}

export interface ThreadSummary {
  id: string;
  agent: string;
  version: string;
  title: string | null;
  created_at: string;
  updated_at: string;
}

export type TranscriptItem =
  | { role: "user"; text: string; version?: string }
  | { role: "assistant"; text: string; model?: string }
  | { role: "error"; text: string }
  | ({ role: "tool" } & ToolResult);

export interface ToolResult {
  id: string;
  name: string;
  input: Record<string, unknown>;
  output: string;
  is_error: boolean;
  commit_hash: string | null;
  url: string | null;
  path: string | null;
  /** Deep agent only: the subagent that made this call (null for the main agent). */
  subagent?: string | null;
}

export interface Thread extends ThreadSummary {
  transcript: TranscriptItem[];
  n_api_messages: number;
}

export type AgentEvent =
  | ContextEvent
  | { type: "text_delta"; text: string }
  | { type: "text_reset" }
  | { type: "message"; text: string; model?: string }
  | { type: "tool_call"; id: string; name: string; input: Record<string, unknown>; subagent?: string | null }
  | ({ type: "tool_result" } & ToolResult)
  | { type: "memory"; memory_commit: string; memories: Record<string, string> }
  | { type: "todos"; todos: Todo[] }
  | { type: "error"; message: string }
  | { type: "done"; memory_commit?: string; usage?: unknown[] };

export interface PlaygroundConfig {
  runtime?: Runtime;
  llm: "claude" | "scripted";
  model: string;
  /** Deep agent only, e.g. "deepagents 0.7.46". */
  framework?: string;
  hub_url: string;
  default_agent: string;
  webhook: WebhookStatus;
}

export interface WebhookStatus {
  registered: boolean;
  webhook_id: string | null;
  callback_url: string | null;
  error: string | null;
}

export interface HubEvent {
  seq: number;
  received_at: string;
  event: {
    id: string;
    type: string;
    created: string;
    data: {
      commit?: {
        repo_owner: string;
        repo_handle: string;
        repo_type: RepoType;
        commit_hash: string;
        created_by: string;
        message: string;
        url: string;
        files_changed: FileChange[];
      };
      [k: string]: unknown;
    };
  };
}
