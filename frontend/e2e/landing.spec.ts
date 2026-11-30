import { expect, test } from "@playwright/test";

test("the front page leads to sign-up and sign-in; signed-in users skip it", async ({ page }) => {
  await page.goto("/");
  await expect(
    page.getByRole("heading", { level: 1, name: /Stop retyping invoices/ }),
  ).toBeVisible();

  // The playground runs the invoice checks in the browser.
  await page.getByRole("button", { name: "Smudged 8 read as 3" }).click();
  await expect(page.getByText("Held for a person")).toBeVisible();

  const header = page.getByRole("banner");
  await header.getByRole("link", { name: "Create account" }).click();
  await expect(page).toHaveURL(/\/register$/);
  const steps = page.getByRole("list", { name: "Getting started" });
  await expect(steps.getByRole("listitem").first()).toHaveAttribute("aria-current", "step");

  await page.goto("/");
  await header.getByRole("link", { name: "Sign in" }).click();
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await expect(page).toHaveURL(/\/o\/[^/]+$/);
});
