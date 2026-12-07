import { diffLines } from "diff";
import { useState } from "react";
import type { DiffChange, DiffSide } from "../api/types";
import { cx, short } from "../util";

function sideText(side: DiffSide): string {
  if (!side) return "";
  if (side.type === "file") return side.content;
  return `→ ${side.type} link: ${side.owner}/${side.repo_handle}${side.commit_hash ? ` @ ${short(side.commit_hash)} (pinned)` : " (follows latest)"}\n`;
}

interface Line {
  kind: "add" | "del" | "ctx" | "gap";
  text: string;
  oldNo?: number;
  newNo?: number;
}

/** Unified line diff with 3 lines of context; long unchanged runs collapse to a gap marker. */
export function unifiedLines(oldText: string, newText: string, context = 3): Line[] {
  const eol = (t: string) => (t && !t.endsWith("\n") ? t + "\n" : t);
  const parts = diffLines(eol(oldText), eol(newText));
  const lines: Line[] = [];
  let o = 1;
  let n = 1;
  for (const part of parts) {
    const rows = part.value.replace(/\n$/, "").split("\n");
    if (part.value === "") continue;
    for (const text of rows) {
      if (part.added) lines.push({ kind: "add", text, newNo: n++ });
      else if (part.removed) lines.push({ kind: "del", text, oldNo: o++ });
      else lines.push({ kind: "ctx", text, oldNo: o++, newNo: n++ });
    }
  }
  const keep = lines.map((l, i) =>
    l.kind !== "ctx" || lines.slice(Math.max(0, i - context), i + context + 1).some((x) => x.kind !== "ctx"),
  );
  const out: Line[] = [];
  lines.forEach((l, i) => {
    if (keep[i]) out.push(l);
    else if (out.length === 0 || out[out.length - 1].kind !== "gap") out.push({ kind: "gap", text: "" });
  });
  return out;
}

function FileDiff({ change }: { change: DiffChange }) {
  const [open, setOpen] = useState(true);
  const lines = unifiedLines(sideText(change.old), sideText(change.new));
  const added = lines.filter((l) => l.kind === "add").length;
  const removed = lines.filter((l) => l.kind === "del").length;
  return (
    <div className="file-diff">
      <button className="file-diff-head" onClick={() => setOpen(!open)}>
        <span className={cx("chev", open && "chev-open")}>›</span>
        <span className={cx("action", `action-${change.action}`)}>{change.action}</span>
        <code>{change.path}</code>
        <span className="diff-stats">
          <span className="plus">+{added}</span> <span className="minus">−{removed}</span>
        </span>
      </button>
      {open && (
        <table className="diff-table">
          <tbody>
            {lines.map((l, i) =>
              l.kind === "gap" ? (
                <tr key={i} className="diff-gap">
                  <td colSpan={3}>⋯</td>
                </tr>
              ) : (
                <tr key={i} className={`diff-${l.kind}`}>
                  <td className="ln">{l.oldNo ?? ""}</td>
                  <td className="ln">{l.newNo ?? ""}</td>
                  <td className="diff-text">
                    <span className="sign">{l.kind === "add" ? "+" : l.kind === "del" ? "−" : " "}</span>
                    {l.text}
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function DiffView({ changes }: { changes: DiffChange[] }) {
  if (changes.length === 0) return <div className="muted pad">No changes.</div>;
  return (
    <div className="diff-view">
      {changes.map((c) => (
        <FileDiff key={c.path} change={c} />
      ))}
    </div>
  );
}
