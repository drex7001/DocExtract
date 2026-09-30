import path from "node:path";

import { expect, test } from "@playwright/test";

// A seed document whose canned Fake-provider answer reads the total as 0 (a prompt injection in the
// document): validation fails, so it lands in review (eval/seed/injected-instructions).
const document = path.resolve(
  import.meta.dirname,
  "../../eval/seed/injected-instructions/document.pdf",
);

test("sign in, upload, review, correct and approve a document", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await expect(page.getByText("No LLM provider is configured.")).toBeVisible();

  await page
    .getByRole("navigation", { name: "Main" })
    .getByRole("link", { name: "Upload" })
    .click();
  await expect(page.getByRole("heading", { name: "Upload" })).toBeVisible();
  await page.getByLabel("Template").selectOption("invoice");
  await page.getByLabel("Files to upload", { exact: true }).setInputFiles(document);
  const upload = page.getByRole("listitem").filter({ hasText: "document.pdf" });
  await expect(upload.getByText("Needs review")).toBeVisible();

  await upload.getByRole("link", { name: "Open" }).click();
  await expect(page.getByRole("heading", { name: "document.pdf" })).toBeVisible();
  await expect(page.getByRole("img", { name: "Page 1" })).toBeVisible();
  const total = page.getByLabel(/^Total/);
  await expect(total).toHaveValue("0");
  await expect(total).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByLabel("Amount, row 1")).toHaveValue("170.00");

  await total.fill("318.00");
  await expect(page.getByText("All checks pass")).toBeVisible();
  await page.getByRole("button", { name: "Save and approve" }).click();
  await expect(page.getByText(/Approved by Demo Owner/)).toBeVisible();

  // The public API returns the approved, corrected data with the exact amount.
  await page.getByRole("tab", { name: "JSON" }).click();
  await expect(page.getByText(/"total": 318\.00/)).toBeVisible();

  await page
    .getByRole("navigation", { name: "Main" })
    .getByRole("link", { name: "Documents" })
    .click();
  const row = page.getByRole("row").filter({ hasText: "document.pdf" });
  await expect(row.getByText("Approved")).toBeVisible();

  await page
    .getByRole("navigation", { name: "Main" })
    .getByRole("link", { name: "Review queue" })
    .click();
  await expect(page.getByText("Nothing to review.")).toBeVisible();
});
