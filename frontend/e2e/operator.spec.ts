import path from "node:path";

import { expect, type Page, test } from "@playwright/test";

// The operator console (§15.2) and the customer analytics pages (§15.1), on the default E2E server: the demo
// organization (owner@example.com) and a platform operator (ops@example.com, scripts/e2e-server.sh).
const document = path.resolve(import.meta.dirname, "../../eval/seed/born-digital/document.pdf");
const screenshots = process.env.E2E_SCREENSHOTS;

async function snap(page: Page, name: string) {
  if (screenshots) {
    await page.screenshot({ path: path.join(screenshots, `${name}.png`), fullPage: true });
  }
}

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test("usage and quality, then the operator console with read-only impersonation", async ({
  page,
}) => {
  // A document, so the usage pages have something to show.
  await signIn(page, "owner@example.com", "password");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Main" });
  await nav.getByRole("link", { name: "Upload" }).click();
  await expect(page.getByRole("heading", { name: "Upload" })).toBeVisible();
  await page.getByLabel("Template").selectOption("invoice");
  await page.getByLabel("Files to upload", { exact: true }).setInputFiles(document);
  await expect(
    page.getByRole("listitem").filter({ hasText: "document.pdf" }).getByText("Completed"),
  ).toBeVisible();

  await nav.getByRole("link", { name: "Usage" }).click();
  await expect(page.getByRole("heading", { name: "Usage" })).toBeVisible();
  await expect(
    page
      .getByRole("table", { name: "By template" })
      .getByRole("cell", { name: "Invoice", exact: true }),
  ).toBeVisible();
  await snap(page, "usage");
  await nav.getByRole("link", { name: "Quality" }).click();
  await expect(page.getByRole("heading", { name: "Quality" })).toBeVisible();
  await snap(page, "quality");
  await page.getByRole("button", { name: "Sign out" }).click();

  // The operator.
  await signIn(page, "ops@example.com", "operator-password");
  // No organization of their own: straight to the console.
  await expect(page.getByRole("heading", { name: "Operator console" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Organizations by plan" })).toBeVisible();
  await snap(page, "console-business");
  await page.getByRole("tab", { name: "Operations" }).click();
  await expect(page.getByRole("table", { name: "Queue" })).toBeVisible();
  await snap(page, "console-operations");
  await page.getByRole("tab", { name: "Organizations" }).click();
  await page.getByLabel("Search organizations").fill("demo");
  await page.getByRole("link", { name: "Demo", exact: true }).click();
  await expect(page.getByRole("heading", { name: /Demo/ })).toBeVisible();
  await snap(page, "console-org");

  await page.getByRole("button", { name: "View as operator (read-only)" }).click();
  await expect(page.getByText(/as a platform operator/)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await snap(page, "impersonation");
  await page.getByRole("button", { name: "Stop viewing" }).click();
  await expect(page.getByRole("heading", { name: "Operator console" })).toBeVisible();
  await page.getByRole("tab", { name: "Operator log" }).click();
  await expect(page.getByRole("cell", { name: "impersonation_started" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "impersonation_ended" })).toBeVisible();
});
