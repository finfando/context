import type {
  Commit,
  CommitResult,
  Delivery,
  Dependent,
  Diff,
  Directory,
  EntryIn,
  HubInfo,
  Ref,
  Repo,
  RepoType,
  SearchResult,
  TagEvent,
  TreeItem,
  Webhook,
} from "./types";

/** Error with the hub's structured payload (code, head_commit_hash, conflicting_paths, …). */
export class ApiError extends Error {
  status: number;
  payload: Record<string, unknown>;
  constructor(status: number, message: string, payload: Record<string, unknown> = {}) {
    super(message);
    this.status = status;
    this.payload = payload;
  }
  get isConflict() {
    return this.status === 409;
  }
}

const SETTINGS_KEY = "ctxhub.settings";

export interface ClientSettings {
  apiKey: string;
  actor: string;
}

export function loadSettings(): ClientSettings {
  try {
    const raw = JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? "{}");
    return { apiKey: raw.apiKey ?? "", actor: raw.actor ?? "human:web" };
  } catch {
    return { apiKey: "", actor: "human:web" };
  }
}

export function saveSettings(s: ClientSettings) {
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(s));
}

export async function request<T>(base: string, path: string, init: RequestInit = {}): Promise<T> {
  const { apiKey, actor } = loadSettings();
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (apiKey) headers.set("X-API-Key", apiKey);
  if (actor) headers.set("X-Ctxhub-Actor", actor);
  const resp = await fetch(base + path, { ...init, headers });
  if (resp.status === 204) return undefined as T;
  const text = await resp.text();
  let data: unknown = undefined;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    const payload = (data && typeof data === "object" ? data : {}) as Record<string, unknown>;
    const detail = payload.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((d) => (d as { msg?: string }).msg ?? JSON.stringify(d)).join("; ")
          : `HTTP ${resp.status}`;
    throw new ApiError(resp.status, message, payload);
  }
  return data as T;
}

const hubReq = <T>(path: string, init?: RequestInit) => request<T>("/api/v1", path, init);
const q = (params: Record<string, string | number | boolean | null | undefined>) => {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  const s = sp.toString();
  return s ? `?${s}` : "";
};
const repoPath = (owner: string, handle: string) => `/repos/${encodeURIComponent(owner)}/${encodeURIComponent(handle)}`;

export const hub = {
  info: () => hubReq<HubInfo>("/info"),

  listRepos: (params: { repo_type?: RepoType; query?: string; is_archived?: boolean | null; limit?: number } = {}) =>
    hubReq<{ repos: Repo[]; total: number }>(`/repos${q({ ...params, is_archived: params.is_archived ?? false })}`),

  getRepo: (owner: string, handle: string) =>
    hubReq<{ repo: Repo }>(repoPath(owner, handle)).then((r) => r.repo),

  createRepo: (body: {
    repo_handle: string;
    repo_type: RepoType;
    owner?: string;
    description?: string;
    readme?: string;
    tags?: string[];
    files?: Record<string, EntryIn>;
    message?: string;
  }) => hubReq<{ repo: Repo; commit: Commit | null }>("/repos", { method: "POST", body: JSON.stringify(body) }),

  updateRepo: (
    owner: string,
    handle: string,
    body: Partial<Pick<Repo, "description" | "readme" | "tags" | "is_archived" | "is_public">>,
  ) => hubReq<{ repo: Repo }>(repoPath(owner, handle), { method: "PATCH", body: JSON.stringify(body) }).then((r) => r.repo),

  deleteRepo: (owner: string, handle: string) => hubReq<void>(repoPath(owner, handle), { method: "DELETE" }),

  dependents: (owner: string, handle: string) =>
    hubReq<{ dependents: Dependent[] }>(`${repoPath(owner, handle)}/dependents`).then((r) => r.dependents),

  listCommits: (owner: string, handle: string, limit = 100, offset = 0) =>
    hubReq<{ commits: Commit[]; total: number }>(`${repoPath(owner, handle)}/commits${q({ limit, offset })}`),

  getCommit: (owner: string, handle: string, ref: string) =>
    hubReq<{ commit: Commit; entries: TreeItem[] }>(`${repoPath(owner, handle)}/commits/${encodeURIComponent(ref)}`),

  commit: (
    owner: string,
    handle: string,
    body: { files: Record<string, EntryIn>; parent_commit?: string | null; message?: string; rebase?: boolean },
  ) => hubReq<CommitResult>(`${repoPath(owner, handle)}/commits`, { method: "POST", body: JSON.stringify(body) }),

  directory: (owner: string, handle: string, version?: string | null) =>
    hubReq<Directory>(`${repoPath(owner, handle)}/directories${q({ version })}`),

  readFile: (owner: string, handle: string, path: string, version?: string | null) =>
    hubReq<{ path: string; content: string; commit_hash: string }>(
      `${repoPath(owner, handle)}/files/${path.split("/").map(encodeURIComponent).join("/")}${q({ version })}`,
    ),

  diff: (owner: string, handle: string, to?: string | null, from?: string | null) =>
    hubReq<Diff>(`${repoPath(owner, handle)}/diff${q({ to, from })}`),

  restore: (owner: string, handle: string, commit: string, keep_prefixes?: string[] | null, message?: string) =>
    hubReq<{ commit: Commit; created: boolean; kept_prefixes: string[] }>(`${repoPath(owner, handle)}/restore`, {
      method: "POST",
      body: JSON.stringify({ commit, keep_prefixes, message }),
    }),

  listTags: (owner: string, handle: string) =>
    hubReq<{ tags: Ref[] }>(`${repoPath(owner, handle)}/tags`).then((r) => r.tags),

  setTag: (owner: string, handle: string, name: string, commit: string) =>
    hubReq<{ tag: Ref }>(`${repoPath(owner, handle)}/tags/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify({ commit }),
    }),

  deleteTag: (owner: string, handle: string, name: string) =>
    hubReq<void>(`${repoPath(owner, handle)}/tags/${encodeURIComponent(name)}`, { method: "DELETE" }),

  tagEvents: (owner: string, handle: string) =>
    hubReq<{ events: TagEvent[] }>(`${repoPath(owner, handle)}/tag-events`).then((r) => r.events),

  search: (query: string) => hubReq<{ results: SearchResult[] }>(`/search${q({ q: query })}`).then((r) => r.results),

  listWebhooks: () => hubReq<{ webhooks: Webhook[] }>("/webhooks").then((r) => r.webhooks),
  createWebhook: (body: { url: string; description?: string; repo_filter?: string | null }) =>
    hubReq<{ webhook: Webhook }>("/webhooks", { method: "POST", body: JSON.stringify(body) }).then((r) => r.webhook),
  updateWebhook: (id: string, body: Partial<Pick<Webhook, "url" | "description" | "repo_filter" | "is_active">>) =>
    hubReq<{ webhook: Webhook }>(`/webhooks/${id}`, { method: "PATCH", body: JSON.stringify(body) }).then((r) => r.webhook),
  revealWebhook: (id: string) => hubReq<{ webhook: Webhook }>(`/webhooks/${id}/secret`).then((r) => r.webhook),
  rollWebhookSecret: (id: string) =>
    hubReq<{ webhook: Webhook }>(`/webhooks/${id}/roll-secret`, { method: "POST" }).then((r) => r.webhook),
  pingWebhook: (id: string) => hubReq<{ event_id: string }>(`/webhooks/${id}/ping`, { method: "POST" }),
  deleteWebhook: (id: string) => hubReq<void>(`/webhooks/${id}`, { method: "DELETE" }),
  deliveries: (id: string) => hubReq<{ deliveries: Delivery[] }>(`/webhooks/${id}/deliveries`).then((r) => r.deliveries),
};
