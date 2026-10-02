import path from "node:path";

import { expect, type Page, test } from "@playwright/test";

// SAML single sign-on end to end (D-041) on the Enterprise E2E server (a throwaway licence, scripts/e2e-enterprise.py)
// with a test identity provider on another origin (scripts/e2e-saml-idp.py): the operator verifies the demo
// organization's domain, its owner imports the IdP's metadata and turns SAML on, then someone new signs in with SSO —
// the IdP posts back cross-site, the request cookie (SameSite=None) binds it to this browser.
const idp = process.env.E2E_IDP_URL ?? "http://127.0.0.1:8769";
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
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

test("a new member signs in with SAML", async ({ page, request }) => {
  // The operator verifies example.com for the demo organization (no DNS in a test).
  await signIn(page, "ops@example.com", "operator-password");
  await expect(page.getByRole("heading", { name: "Operator console" })).toBeVisible();
  await expect(page.getByText(/Enterprise licence for E2E/)).toBeVisible();
  await page.getByRole("tab", { name: "Organizations" }).click();
  await page.getByRole("link", { name: "Demo", exact: true }).click();
  await page.getByLabel("Domain").fill("example.com");
  await page.getByRole("button", { name: "Verify domain" }).click();
  await expect(page.getByText("example.com — verified (operator)")).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();

  // The owner configures SAML from the identity provider's metadata.
  const metadata = await (await request.get(`${idp}/metadata`)).text();
  await signIn(page, "owner@example.com", "password");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await page.goto("/o/demo/settings?tab=security");
  await expect(page.getByText("example.com", { exact: true })).toBeVisible();
  await page.getByLabel("Identity provider metadata (XML)").fill(metadata);
  await page.getByLabel("Turn on SAML sign-in").check();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Saved.")).toBeVisible();
  await expect(page.getByText(/Signing certificate CN=Test IdP/)).toBeVisible();
  await snap(page, "sso-settings");
  await page.getByRole("button", { name: "Sign out" }).click();

  // Someone new: email → SSO → the identity provider → back, signed in, a member with the default role.
  await page.goto("/login");
  await page.getByLabel("Email").fill("grace@example.com");
  await page.getByRole("button", { name: "Sign in with SSO" }).click();
  await expect(page.getByRole("heading", { name: "Test identity provider" })).toBeVisible();
  expect(new URL(page.url()).origin).toBe(new URL(idp).origin);
  await page.getByLabel("Email").fill("grace@example.com");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await expect(page).toHaveURL(/\/o\/demo/);
  await snap(page, "sso-signed-in");
  const me = (await (await page.request.get("/api/internal/auth/session")).json()) as {
    user: { email: string } | null;
  };
  expect(me.user?.email).toBe("grace@example.com");
});
