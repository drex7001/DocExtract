import path from "node:path";

import { expect, type Page, test } from "@playwright/test";

// A born-digital seed invoice; the Fake provider's canned answer for it is fitted to whatever template
// extracts it, so a custom template gets the invoice values plus nulls for its own fields.
const sample = path.resolve(import.meta.dirname, "../../eval/seed/born-digital/document.pdf");
const screenshots = process.env.E2E_SCREENSHOTS;

async function snap(page: Page, name: string) {
  if (screenshots) {
    await page.screenshot({ path: path.join(screenshots, `${name}.png`), fullPage: true });
  }
}

test("duplicate a built-in, add a field, test it on a sample, publish and extract with it", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Main" });

  // A sample document to test on.
  await nav.getByRole("link", { name: "Upload" }).click();
  await page.getByLabel("Template").selectOption("invoice");
  await page.getByLabel("Files to upload", { exact: true }).setInputFiles(sample);
  await expect(
    page.getByRole("listitem").filter({ hasText: "document.pdf" }).getByText("Completed"),
  ).toBeVisible();

  // The gallery: the four built-ins of the first release.
  await nav.getByRole("link", { name: "Templates" }).click();
  await expect(page.getByRole("heading", { name: "Templates", exact: true })).toBeVisible();
  const gallery = page.getByRole("region", { name: "Built-in templates" });
  for (const name of ["Invoice", "Credit note", "Receipt", "Purchase order"]) {
    await expect(gallery.getByText(name, { exact: true })).toBeVisible();
  }
  await snap(page, "01-library");

  await gallery
    .getByRole("article", { name: "Invoice" })
    .getByRole("button", { name: "Duplicate" })
    .click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill("Invoice with PO");
  await dialog.getByLabel("Key").fill("invoice_po");
  await dialog.getByRole("button", { name: "Create draft" }).click();
  await expect(page.getByRole("heading", { name: "Invoice with PO" })).toBeVisible();
  await expect(page.getByText(/Valid · 21 fields/)).toBeVisible();

  // A new field, checked live by the server.
  await page.getByRole("button", { name: "Add field", exact: true }).click();
  const key = page.getByLabel("Key of new_field");
  await key.fill("po_reference");
  await page.getByLabel("Description of po_reference").fill("The buyer's purchase order number.");
  await expect(page.getByText(/Valid · 22 fields/)).toBeVisible();
  await page.getByLabel("Key of po_reference").fill("PO Reference");
  await expect(page.getByRole("alert", { name: "Template problems" })).toBeVisible();
  await snap(page, "02-builder-problem");
  await page.getByLabel("Key of PO Reference").fill("po_reference");
  await expect(page.getByText(/Valid · 22 fields/)).toBeVisible();
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByText(/Draft saved/)).toBeVisible();

  await page.getByRole("tab", { name: "Schema" }).click();
  await expect(page.getByLabel("Portable schema")).toContainText('"po_reference"');

  // Test on the sample: the canned invoice values come back, the new field is null.
  await page.getByRole("tab", { name: "Test on sample" }).click();
  await page
    .getByRole("radio", { name: /document\.pdf/ })
    .first()
    .check();
  await page.getByRole("button", { name: "Run test" }).click();
  await page
    .getByRole("dialog", { name: "Run a test" })
    .getByRole("button", { name: "Run test" })
    .click();
  const result = page.getByLabel("Test result");
  await expect(result.getByText("Completed")).toBeVisible();
  await expect(result.getByLabel(/^Invoice number/)).toHaveValue("INV-2026-0419");
  await expect(result.getByLabel(/^Po reference/)).toHaveValue("");
  await expect(result.getByText("All checks pass")).toBeVisible();
  await snap(page, "03-test-on-sample");

  await page.getByRole("button", { name: "Publish" }).click();
  await page
    .getByRole("dialog", { name: "Publish version 1" })
    .getByRole("button", { name: "Publish" })
    .click();
  await expect(page.getByText(/Version 1 published/)).toBeVisible();
  await page.getByRole("tab", { name: "Versions" }).click();
  await expect(page.getByText(/v1 · current/)).toBeVisible();
  await snap(page, "04-published");

  // Uploads can now name the template.
  await nav.getByRole("link", { name: "Upload" }).click();
  await page.getByLabel("Template").selectOption("invoice_po");
  await page.getByLabel("Files to upload", { exact: true }).setInputFiles(sample);
  const upload = page.getByRole("listitem").filter({ hasText: "document.pdf" }).first();
  await expect(upload.getByText("Completed")).toBeVisible();
  await upload.getByRole("link", { name: "Open" }).click();
  await expect(page.getByLabel(/^Po reference/)).toHaveValue("");
  await expect(page.getByText(/Invoice with PO/).first()).toBeVisible();
});
