import { defineConfig, devices } from "@playwright/test";

// End to end against a real server: `scripts/e2e-server.sh` (fresh database, demo organization,
// `docextract all` serving the built SPA with its embedded worker, the Fake LLM provider). Point
// E2E_BASE_URL at a running instance instead to skip starting one.
const port = process.env.E2E_PORT ?? "8766";
const baseURL = process.env.E2E_BASE_URL ?? `http://localhost:${port}`;

export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  use: { baseURL, trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: process.env.E2E_BASE_URL
    ? undefined
    : {
        command: "bash ../scripts/e2e-server.sh",
        url: `${baseURL}/healthz`,
        timeout: 180_000,
        reuseExistingServer: !process.env.CI,
        stdout: "pipe",
        env: { E2E_PORT: port },
      },
});
