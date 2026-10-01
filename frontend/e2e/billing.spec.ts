import path from "node:path";

import { expect, type Page, test } from "@playwright/test";

// Runs against the billing server (playwright.config.ts: `DOCEXTRACT_BILLING_PROVIDER=fake`, D-037): plans,
// entitlements and the credit ledger as in the cloud, with purchases confirmed on a local page.
const document = path.resolve(import.meta.dirname, "../../eval/seed/born-digital/document.pdf");
const screenshots = process.env.E2E_SCREENSHOTS;

async function snap(page: Page, name: string) {
  if (screenshots) {
    await page.screenshot({ path: path.join(screenshots, `${name}.png`), fullPage: true });
  }
}

function nav(page: Page) {
  return page.getByRole("navigation", { name: "Main" });
}

test("Free plan limits, subscribe, top up, upgrade, and pages charged per document", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();

  // Free: built-in templates only.
  await nav(page).getByRole("link", { name: "Templates" }).click();
  await expect(page.getByRole("button", { name: "New template" })).toBeDisabled();
  await expect(page.getByText(/Custom templates come with paid plans/)).toBeVisible();

  await nav(page).getByRole("link", { name: "Billing" }).click();
  await expect(page.getByRole("heading", { name: "Billing" })).toBeVisible();
  const current = page.getByLabel("Current plan");
  await expect(current.getByText("Free plan", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Pages left")).toHaveText("50");
  await snap(page, "billing-free");

  // Subscribe to Starter through the fake checkout.
  await page.getByRole("button", { name: "Choose Starter" }).click();
  await expect(page.getByRole("heading", { name: "Starter plan" })).toBeVisible();
  await snap(page, "billing-fake-checkout");
  await page.getByRole("button", { name: "Pay $19" }).click();
  await expect(page.getByText(/Payment received/)).toBeVisible();
  await expect(current.getByText("Starter plan", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Pages left")).toHaveText("1,000");

  // A top-up pack of the Starter plan.
  await page.getByRole("button", { name: "Buy 1,000 pages for $20" }).click();
  await page.getByRole("button", { name: "Pay $20" }).click();
  await expect(page.getByLabel("Pages left")).toHaveText("2,000");

  // Upgrade to Growth: applies at once.
  await page.getByRole("button", { name: "Upgrade to Growth" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Upgrade now" }).click();
  await expect(current.getByText("Growth plan", { exact: true })).toBeVisible();
  await snap(page, "billing-growth");

  // Custom templates are available now.
  await nav(page).getByRole("link", { name: "Templates" }).click();
  await expect(page.getByRole("button", { name: "New template" })).toBeEnabled();

  // A document is charged its pages; the credit history shows the reservation and the charge.
  await nav(page).getByRole("link", { name: "Upload" }).click();
  await expect(page.getByRole("heading", { name: "Upload" })).toBeVisible();
  await page.getByLabel("Template").selectOption("invoice");
  await page.getByLabel("Files to upload", { exact: true }).setInputFiles(document);
  const upload = page.getByRole("listitem").filter({ hasText: "document.pdf" });
  await expect(upload.getByText("Completed")).toBeVisible();
  await nav(page).getByRole("link", { name: "Billing" }).click();
  await expect(page.getByRole("cell", { name: /^Charged/ })).toBeVisible();
  await expect(page.getByRole("cell", { name: "Reserved", exact: true })).toBeVisible();
  await snap(page, "billing-history");
});
