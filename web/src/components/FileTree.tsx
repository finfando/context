import { useState } from "react";
import type { TreeItem } from "../api/types";
import { buildTree, cx, short, type TreeNode } from "../util";

function Node({
  node,
  depth,
  selected,
  onSelect,
  items,
}: {
  node: TreeNode;
  depth: number;
  selected: string | null;
  onSelect: (path: string) => void;
  items: Map<string, TreeItem>;
}) {
  const [open, setOpen] = useState(true);
  const pad = { paddingLeft: 10 + depth * 14 };
  if (node.kind === "dir") {
    return (
      <>
        <button className="tree-row tree-dir" style={pad} onClick={() => setOpen(!open)}>
          <span className={cx("chev", open && "chev-open")}>›</span>
          {node.name}/
        </button>
        {open &&
          node.children.map((c) => (
            <Node key={c.path} node={c} depth={depth + 1} selected={selected} onSelect={onSelect} items={items} />
          ))}
      </>
    );
  }
  const item = items.get(node.path);
  const link = item && item.type !== "file" ? item : null;
  return (
    <button
      className={cx("tree-row", selected === node.path && "tree-selected", link && "tree-link")}
      style={pad}
      onClick={() => onSelect(node.path)}
      title={link ? `${link.type} link → ${link.owner}/${link.repo_handle}` : node.path}
    >
      <span className="tree-icon">{link ? "⇢" : ""}</span>
      <span className="tree-name">{node.name}</span>
      {link && (
        <span className={cx("tree-meta", link.error && "text-error")}>
          {link.error ? "broken" : `${link.type}${link.pinned ? ` @${short(link.commit_hash)}` : ""}`}
        </span>
      )}
    </button>
  );
}

export function FileTree({
  entries,
  selected,
  onSelect,
}: {
  entries: TreeItem[];
  selected: string | null;
  onSelect: (path: string) => void;
}) {
  const items = new Map(entries.map((e) => [e.path, e]));
  const tree = buildTree(entries);
  return (
    <nav className="tree" aria-label="Files">
      {tree.map((n) => (
        <Node key={n.path} node={n} depth={0} selected={selected} onSelect={onSelect} items={items} />
      ))}
    </nav>
  );
}
