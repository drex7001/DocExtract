import path from "node:path";

import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// In development the SPA runs on Vite (5173) and proxies backend paths to FastAPI.
// In production FastAPI serves the built files from frontend/dist (same origin, strict CSP).
const apiTarget = process.env.VITE_API_PROXY_TARGET ?? "http://localhost:8000";
const backendPaths = [
  "/api",
  "/v1",
  "/files",
  "/docs",
  "/billing",
  "/saml",
  "/scim",
  "/healthz",
  "/readyz",
];

export default defineConfig({
  plugins: [tanstackRouter({ target: "react", autoCodeSplitting: true }), react(), tailwindcss()],
  resolve: {
    alias: { "@": path.resolve(import.meta.dirname, "src") },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: Object.fromEntries(backendPaths.map((prefix) => [prefix, { target: apiTarget }])),
  },
  build: {
    outDir: "dist",
    assetsDir: "assets",
    sourcemap: false,
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
