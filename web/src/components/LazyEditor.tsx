import { lazy, Suspense, type ComponentProps } from "react";
import { Spinner } from "./ui";

// CodeMirror is most of the bundle; load it only when someone starts editing.
const Editor = lazy(() => import("./Editor").then((m) => ({ default: m.Editor })));

export function LazyEditor(props: ComponentProps<typeof Editor>) {
  return (
    <Suspense fallback={<Spinner label="Loading editor…" />}>
      <Editor {...props} />
    </Suspense>
  );
}
