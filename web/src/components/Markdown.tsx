import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { isJson, isMarkdown, splitFrontmatter } from "../util";

export function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}

/** Preview a file: Markdown with its YAML frontmatter as a table, JSON pretty-printed, else plain text. */
export function FilePreview({ path, content }: { path: string; content: string }) {
  if (isMarkdown(path)) {
    const { meta, body } = splitFrontmatter(content);
    return (
      <div>
        {meta.length > 0 && (
          <table className="frontmatter">
            <tbody>
              {meta.map(([k, v]) => (
                <tr key={k}>
                  <th>{k}</th>
                  <td>{v}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <Markdown text={body} />
      </div>
    );
  }
  let shown = content;
  if (isJson(path)) {
    try {
      shown = JSON.stringify(JSON.parse(content), null, 2);
    } catch {
      /* show as-is */
    }
  }
  return <pre className="code-block">{shown}</pre>;
}
