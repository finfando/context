import { useEffect, useState } from "react";
import { hub, loadSettings, saveSettings } from "../api/hub";
import type { HubInfo } from "../api/types";
import { ErrorBox, useToast } from "../components/ui";

export function SettingsPage() {
  const toast = useToast();
  const [settings, setSettings] = useState(loadSettings);
  const [info, setInfo] = useState<HubInfo | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    hub.info().then(setInfo, setError);
  }, []);

  return (
    <div className="page page-narrow">
      <h1>Settings</h1>
      <p className="muted">Stored in this browser only.</p>
      <section className="card pad-lg">
        <label className="field">
          <span>Your name (commit author)</span>
          <input value={settings.actor} onChange={(e) => setSettings({ ...settings, actor: e.target.value })} />
          <small className="muted">Sent as X-Ctxhub-Actor and recorded on every commit and promotion you make.</small>
        </label>
        <label className="field">
          <span>API key</span>
          <input
            type="password"
            value={settings.apiKey}
            onChange={(e) => setSettings({ ...settings, apiKey: e.target.value })}
            placeholder={info?.auth_enabled ? "required by this hub" : "not required by this hub"}
          />
          <small className="muted">Only needed when the hub sets CTXHUB_API_KEYS.</small>
        </label>
        <button
          className="btn btn-primary"
          onClick={() => {
            saveSettings(settings);
            toast("Saved");
            hub.info().then(setInfo, setError);
          }}
        >
          Save
        </button>
      </section>
      <ErrorBox error={error} />
      {info && (
        <section className="card pad-lg section">
          <h3>Hub</h3>
          <table className="kv">
            <tbody>
              <tr>
                <th>Version</th>
                <td>{info.version}</td>
              </tr>
              <tr>
                <th>Default owner</th>
                <td>{info.default_owner}</td>
              </tr>
              <tr>
                <th>Environments</th>
                <td>{info.environments.join(", ")}</td>
              </tr>
              <tr>
                <th>Auth</th>
                <td>{info.auth_enabled ? "API key required" : "open (local mode)"}</td>
              </tr>
              <tr>
                <th>Limits</th>
                <td>
                  {Math.round(info.limits.max_file_bytes / 1024)} KB per file, {info.limits.max_tree_entries} entries per commit
                </td>
              </tr>
              <tr>
                <th>LangSmith-compatible API</th>
                <td>
                  <code>{`${window.location.origin}/langsmith`}</code>
                </td>
              </tr>
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
