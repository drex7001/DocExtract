import { defineConfig, devices } from "@playwright/test";

// End to end against a real server: `scripts/e2e-server.sh` (fresh database, demo organization,
// `docextract all` serving the built SPA with its embedded worker, the Fake LLM provider). A second
// server has billing on (the fake provider, D-037) for `billing.spec.ts`. Point E2E_BASE_URL /
// E2E_BILLING_BASE_URL at running instances instead to skip starting them.
const port = process.env.E2E_PORT ?? "8766";
const billingPort = process.env.E2E_BILLING_PORT ?? "8767";
const baseURL = process.env.E2E_BASE_URL ?? `http://localhost:${port}`;
const billingURL = process.env.E2E_BILLING_BASE_URL ?? `http://localhost:${billingPort}`;

function server(url: string, env: Record<string, string>) {
  return {
    command: "bash ../scripts/e2e-server.sh",
    url: `${url}/healthz`,
    timeout: 180_000,
    reuseExistingServer: !process.env.CI,
    stdout: "pipe" as const,
    env,
  };
}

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
  projects: [
    {
      name: "chromium",
      testIgnore: /billing\.spec\.ts/,
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "billing",
      testMatch: /billing\.spec\.ts/,
      use: { ...devices["Desktop Chrome"], baseURL: billingURL },
    },
  ],
  webServer: [
    ...(process.env.E2E_BASE_URL ? [] : [server(baseURL, { E2E_PORT: port })]),
    ...(process.env.E2E_BILLING_BASE_URL
      ? []
      : [
          server(billingURL, {
            E2E_PORT: billingPort,
            E2E_DB: "docextract_e2e_billing",
            E2E_BILLING_PROVIDER: "fake",
          }),
        ]),
  ],
});
