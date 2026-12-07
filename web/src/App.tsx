import { useEffect, useState } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router-dom";
import { hub } from "./api/hub";
import type { HubInfo } from "./api/types";
import { HubList } from "./pages/HubList";
import { Playground } from "./pages/Playground";
import { RepoPage } from "./pages/RepoPage";
import { SettingsPage } from "./pages/SettingsPage";
import { WebhooksPage } from "./pages/WebhooksPage";
import { cx } from "./util";

function Status() {
  const [info, setInfo] = useState<HubInfo | null>(null);
  const [down, setDown] = useState(false);
  useEffect(() => {
    let alive = true;
    const check = () =>
      hub
        .info()
        .then((i) => alive && (setInfo(i), setDown(false)))
        .catch(() => alive && setDown(true));
    check();
    const t = setInterval(check, 15000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);
  return (
    <span className={cx("status", down ? "status-down" : "status-up")} title={down ? "Hub API unreachable" : "Hub API reachable"}>
      <span className="dot" />
      {down ? "hub offline" : info ? `hub v${info.version}${info.auth_enabled ? " · auth" : ""}` : "connecting…"}
    </span>
  );
}

export function App() {
  return (
    <div className="app">
      <header className="topbar">
        <NavLink to="/hub" className="brand">
          <img src="/favicon.svg" alt="" width={22} height={22} />
          ctxhub
        </NavLink>
        <nav className="mainnav">
          <NavLink to="/hub">Context hub</NavLink>
          <NavLink to="/playground">Playground</NavLink>
          <NavLink to="/webhooks">Webhooks</NavLink>
          <NavLink to="/settings">Settings</NavLink>
        </nav>
        <div className="spacer" />
        <Status />
      </header>
      <main className="content">
        <Routes>
          <Route path="/" element={<Navigate to="/playground" replace />} />
          <Route path="/hub" element={<HubList />} />
          <Route path="/hub/:owner/:handle" element={<RepoPage />} />
          <Route path="/playground" element={<Playground />} />
          <Route path="/webhooks" element={<WebhooksPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<div className="page">Not found.</div>} />
        </Routes>
      </main>
    </div>
  );
}
