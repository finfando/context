import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev server: the hub API (/api, /langsmith) and the playground agent (/agent/*)
// are proxied so the browser only ever talks to one origin, as in production (nginx).
const HUB = process.env.CTXHUB_API_URL ?? "http://localhost:8000";
const AGENT = process.env.PLAYGROUND_URL ?? "http://localhost:8001";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    host: true,
    proxy: {
      "/api": { target: HUB, changeOrigin: true },
      "/langsmith": { target: HUB, changeOrigin: true },
      "/agent": { target: AGENT, changeOrigin: true, rewrite: (p) => p.replace(/^\/agent/, "") },
    },
  },
  preview: {
    port: 4173,
    proxy: {
      "/api": { target: HUB, changeOrigin: true },
      "/agent": { target: AGENT, changeOrigin: true, rewrite: (p) => p.replace(/^\/agent/, "") },
    },
  },
});
