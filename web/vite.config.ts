import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev server: the hub API (/api, /langsmith) and the two playground runtimes, the classic
// agent (/agent/*) and the LangChain deep agent (/deepagent/*), are proxied so the browser
// only ever talks to one origin, as in production (nginx).
const HUB = process.env.CTXHUB_API_URL ?? "http://localhost:8000";
const AGENT = process.env.PLAYGROUND_URL ?? "http://localhost:8001";
const DEEPAGENT = process.env.DEEPAGENT_URL ?? "http://localhost:8002";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    host: true,
    proxy: {
      "/api": { target: HUB, changeOrigin: true },
      "/langsmith": { target: HUB, changeOrigin: true },
      "/agent": { target: AGENT, changeOrigin: true, rewrite: (p) => p.replace(/^\/agent/, "") },
      "/deepagent": { target: DEEPAGENT, changeOrigin: true, rewrite: (p) => p.replace(/^\/deepagent/, "") },
    },
  },
  preview: {
    port: 4173,
    proxy: {
      "/api": { target: HUB, changeOrigin: true },
      "/agent": { target: AGENT, changeOrigin: true, rewrite: (p) => p.replace(/^\/agent/, "") },
      "/deepagent": { target: DEEPAGENT, changeOrigin: true, rewrite: (p) => p.replace(/^\/deepagent/, "") },
    },
  },
});
