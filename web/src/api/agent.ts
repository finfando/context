import { request } from "./hub";
import type { AgentEvent, ContextEvent, HubEvent, PlaygroundConfig, Thread, ThreadSummary, WebhookStatus } from "./types";

/** The playground agent service is served under /agent (proxied by Vite in dev, nginx in Docker). */
const BASE = "/agent/api";
const agentReq = <T>(path: string, init?: RequestInit) => request<T>(BASE, path, init);

export const agentApi = {
  config: () => agentReq<PlaygroundConfig>("/config"),
  seed: () => agentReq<{ created: string[] }>("/seed", { method: "POST" }),
  context: (agentId: string, version: string) =>
    agentReq<ContextEvent>(`/context?agent_id=${encodeURIComponent(agentId)}&version=${encodeURIComponent(version)}`),
  threads: (agentId?: string) =>
    agentReq<{ threads: ThreadSummary[] }>(`/threads${agentId ? `?agent_id=${encodeURIComponent(agentId)}` : ""}`).then(
      (r) => r.threads,
    ),
  createThread: (agent: string, version: string) =>
    agentReq<{ thread: Thread }>("/threads", { method: "POST", body: JSON.stringify({ agent, version }) }).then((r) => r.thread),
  getThread: (id: string) => agentReq<{ thread: Thread }>(`/threads/${id}`).then((r) => r.thread),
  updateThread: (id: string, body: { title?: string; version?: string }) =>
    agentReq<{ thread: Thread }>(`/threads/${id}`, { method: "PATCH", body: JSON.stringify(body) }).then((r) => r.thread),
  deleteThread: (id: string) => agentReq<void>(`/threads/${id}`, { method: "DELETE" }),
  hubEvents: (after: number) => agentReq<{ events: HubEvent[]; webhook: WebhookStatus }>(`/hub-events?after=${after}`),

  /**
   * Send a message and stream the agent's events (Server-Sent Events over a POST).
   * EventSource only supports GET, so the stream is parsed from fetch's body.
   */
  async sendMessage(
    threadId: string,
    content: string,
    version: string | undefined,
    onEvent: (e: AgentEvent) => void,
    signal?: AbortSignal,
  ): Promise<void> {
    const resp = await fetch(`${BASE}/threads/${threadId}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({ content, version }),
      signal,
    });
    if (!resp.ok || !resp.body) {
      let detail = `HTTP ${resp.status}`;
      try {
        detail = (await resp.json()).detail ?? detail;
      } catch {
        /* not JSON */
      }
      throw new Error(detail);
    }
    const reader = resp.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let sep: number;
      while ((sep = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, sep);
        buffer = buffer.slice(sep + 2);
        const data = frame
          .split("\n")
          .filter((l) => l.startsWith("data:"))
          .map((l) => l.slice(5).trimStart())
          .join("\n");
        if (data) onEvent(JSON.parse(data) as AgentEvent);
      }
    }
  },
};
