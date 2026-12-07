import { json } from "@codemirror/lang-json";
import { markdown } from "@codemirror/lang-markdown";
import { EditorView } from "@codemirror/view";
import CodeMirror from "@uiw/react-codemirror";
import { useMemo } from "react";
import { isJson, isMarkdown } from "../util";

export function Editor({
  path,
  value,
  onChange,
  height = "60vh",
}: {
  path: string;
  value: string;
  onChange: (v: string) => void;
  height?: string;
}) {
  const extensions = useMemo(() => {
    const ext = [EditorView.lineWrapping];
    if (isMarkdown(path)) ext.push(markdown());
    else if (isJson(path)) ext.push(json());
    return ext;
  }, [path]);
  return (
    <div className="editor">
      <CodeMirror
        value={value}
        height={height}
        extensions={extensions}
        onChange={onChange}
        basicSetup={{ foldGutter: false, highlightActiveLine: true }}
        aria-label={`Editor for ${path}`}
      />
    </div>
  );
}
