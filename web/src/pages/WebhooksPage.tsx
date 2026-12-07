import { useEffect, useState } from "react";
import { hub } from "../api/hub";
import type { Delivery, Webhook } from "../api/types";
import { Empty, ErrorBox, Spinner, useToast } from "../components/ui";
import { cx, timeAgo } from "../util";

function Deliveries({ id }: { id: string }) {
  const [rows, setRows] = useState<Delivery[] | null>(null);
  useEffect(() => {
    const load = () => hub.deliveries(id).then(setRows, () => setRows([]));
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [id]);
  if (rows === null) return <Spinner />;
  if (rows.length === 0) return <p className="muted small pad">No deliveries yet.</p>;
  return (
    <table className="table small">
      <thead>
        <tr>
          <th>Event</th>
          <th>Status</th>
          <th>Attempts</th>
          <th>Last response</th>
          <th>Created</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((d) => (
          <tr key={d.id}>
            <td>
              <code>{d.event_type}</code>
            </td>
            <td>
              <span className={cx("status-chip", `status-${d.status}`)}>{d.status}</span>
            </td>
            <td>{d.attempts}</td>
            <td className="ellipsis" title={d.last_error ?? ""}>
              {d.last_status_code ?? ""} {d.last_error ?? ""}
            </td>
            <td className="nowrap">{timeAgo(d.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function HookRow({ hook, onChanged }: { hook: Webhook; onChanged: () => void }) {
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const run = async (fn: () => Promise<unknown>, msg?: string) => {
    try {
      await fn();
      if (msg) toast(msg);
      onChanged();
    } catch (e) {
      setError(e);
    }
  };
  return (
    <div className="card hook">
      <div className="row gap">
        <span className={cx("dot", hook.is_active ? "dot-on" : "dot-off")} />
        <code className="hook-url">{hook.url}</code>
        <span className="muted small">{hook.repo_filter ? `only ${hook.repo_filter}` : "all repos"}</span>
        <span className="spacer" />
        <button className="btn btn-sm" onClick={() => run(() => hub.pingWebhook(hook.id), "Ping queued")}>
          Ping
        </button>
        <button className="btn btn-sm" onClick={() => run(() => hub.updateWebhook(hook.id, { is_active: !hook.is_active }))}>
          {hook.is_active ? "Disable" : "Enable"}
        </button>
        <button className="btn btn-sm" onClick={() => setOpen(!open)}>
          {open ? "Hide deliveries" : "Deliveries"}
        </button>
        <button
          className="btn btn-sm btn-danger-ghost"
          onClick={() => confirm(`Delete webhook to ${hook.url}?`) && run(() => hub.deleteWebhook(hook.id), "Webhook deleted")}
        >
          Delete
        </button>
      </div>
      {hook.description && <div className="muted small">{hook.description}</div>}
      <div className="row gap small">
        <span className="muted">Signing secret</span>
        <code>{secret ?? hook.secret_preview}</code>
        {secret === null ? (
          <button className="link-btn" onClick={() => hub.revealWebhook(hook.id).then((h) => setSecret(h.secret), setError)}>
            reveal
          </button>
        ) : (
          <button className="link-btn" onClick={() => setSecret(null)}>
            hide
          </button>
        )}
        <button
          className="link-btn"
          onClick={() =>
            confirm("Roll the secret? Receivers must update before the next delivery.") &&
            hub.rollWebhookSecret(hook.id).then((h) => (setSecret(h.secret), toast("Secret rolled")), setError)
          }
        >
          roll
        </button>
      </div>
      <ErrorBox error={error} />
      {open && <Deliveries id={hook.id} />}
    </div>
  );
}

export function WebhooksPage() {
  const toast = useToast();
  const [hooks, setHooks] = useState<Webhook[] | null>(null);
  const [url, setUrl] = useState("");
  const [filter, setFilter] = useState("");
  const [description, setDescription] = useState("");
  const [created, setCreated] = useState<Webhook | null>(null);
  const [error, setError] = useState<unknown>(null);
  const load = () => hub.listWebhooks().then(setHooks, setError);
  useEffect(() => {
    load();
  }, []);

  const create = async () => {
    try {
      const h = await hub.createWebhook({ url, description, repo_filter: filter || null });
      setCreated(h);
      setUrl("");
      setFilter("");
      setDescription("");
      toast("Webhook created");
      load();
    } catch (e) {
      setError(e);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Webhooks</h1>
          <p className="muted">
            The hub POSTs <code>context_hub.commit.created.v1</code> after every commit, signed with HMAC-SHA256 in{" "}
            <code>X-Ctxhub-Signature</code>. Failed deliveries are retried up to 4 times with backoff.
          </p>
        </div>
      </div>
      <ErrorBox error={error} />
      <section className="card pad-lg">
        <h3>Add webhook</h3>
        <div className="row gap wrap">
          <input className="grow" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/hooks/ctxhub" aria-label="URL" />
          <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="owner/repo (optional)" aria-label="Repo filter" />
          <input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="description" aria-label="Description" />
          <button className="btn btn-primary" disabled={!url} onClick={create}>
            Add
          </button>
        </div>
        {created?.secret && (
          <div className="note small">
            Signing secret for {created.url}: <code>{created.secret}</code>. Verify with{" "}
            <code>sha256=HMAC_SHA256(secret, raw_body)</code>.
          </div>
        )}
      </section>
      <section className="section">
        {hooks === null ? (
          <Spinner />
        ) : hooks.length === 0 ? (
          <Empty title="No webhooks.">The playground registers one automatically when PLAYGROUND_PUBLIC_URL is set.</Empty>
        ) : (
          hooks.map((h) => <HookRow key={h.id} hook={h} onChanged={load} />)
        )}
      </section>
    </div>
  );
}
