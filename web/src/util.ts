export const short = (hash?: string | null) => (hash ? hash.slice(0, 8) : "—");

export function cx(...names: (string | false | null | undefined)[]) {
  return names.filter(Boolean).join(" ");
}

export function timeAgo(iso?: string | null): string {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  const s = Math.round((Date.now() - then) / 1000);
  if (s < 10) return "just now";
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}h ago`;
  const d = Math.round(h / 24);
  if (d < 30) return `${d}d ago`;
  return new Date(iso).toLocaleDateString();
}

export function formatBytes(n: number) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

const FRONTMATTER = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?/;

/** Split YAML frontmatter (simple `key: value` pairs) from a Markdown body. */
export function splitFrontmatter(text: string): { meta: [string, string][]; body: string } {
  const m = FRONTMATTER.exec(text);
  if (!m) return { meta: [], body: text };
  const meta: [string, string][] = [];
  for (const line of m[1].split(/\r?\n/)) {
    const kv = /^([A-Za-z0-9_-]+):\s*(.*)$/.exec(line);
    if (kv) meta.push([kv[1], kv[2].replace(/^["']|["']$/g, "")]);
  }
  return { meta, body: text.slice(m[0].length) };
}

export const isMarkdown = (path: string) => /\.(md|markdown|mdx)$/i.test(path);
export const isJson = (path: string) => /\.json$/i.test(path);

export interface TreeNode {
  name: string;
  path: string;
  kind: "dir" | "file" | "link";
  children: TreeNode[];
}

/** Build a nested tree from flat paths. Links are leaves (their content lives in another repo). */
export function buildTree(entries: { path: string; type: string }[]): TreeNode[] {
  const root: TreeNode = { name: "", path: "", kind: "dir", children: [] };
  for (const e of entries) {
    const parts = e.path.split("/");
    let node = root;
    parts.forEach((part, i) => {
      const path = parts.slice(0, i + 1).join("/");
      const last = i === parts.length - 1;
      let child = node.children.find((c) => c.name === part);
      if (!child) {
        child = { name: part, path, kind: last ? (e.type === "file" ? "file" : "link") : "dir", children: [] };
        node.children.push(child);
      }
      node = child;
    });
  }
  const sort = (n: TreeNode) => {
    n.children.sort((a, b) => (a.kind === "dir") === (b.kind === "dir") ? a.name.localeCompare(b.name) : a.kind === "dir" ? -1 : 1);
    n.children.forEach(sort);
  };
  sort(root);
  return root.children;
}

export function parseIdentifier(id: string): { owner: string; handle: string } {
  const [owner, handle] = id.includes("/") ? id.split("/", 2) : ["default", id];
  return { owner, handle };
}

export const hubLink = (owner: string, handle: string, params: Record<string, string | undefined> = {}) => {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) sp.set(k, v);
  const s = sp.toString();
  return `/hub/${owner}/${handle}${s ? `?${s}` : ""}`;
};

/** Convert a hub commit URL (absolute, from the API) to an in-app path. */
export function inAppUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const u = new URL(url, window.location.origin);
    return u.pathname + u.search;
  } catch {
    return null;
  }
}
