import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { apiError, meta, mockApi, renderRoute, session, signedInRoutes, user } from "./render";

function anonymousRoutes(extra: Record<string, unknown> = {}) {
  return {
    "GET /api/internal/meta": { ...meta, oidc_providers: [{ id: "google", name: "Google" }] },
    "GET /api/internal/auth/session": session(null),
    ...extra,
  };
}

async function fillAndSubmit(email = "ada@example.com", password = "correct horse battery") {
  await userEvent.type(await screen.findByLabelText("Email"), email);
  await userEvent.type(screen.getByLabelText("Password"), password);
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("login page", () => {
  it("signs in with a password, sends the CSRF token and continues to `next`", async () => {
    let signedIn = false;
    const api = mockApi({
      ...signedInRoutes(),
      ...anonymousRoutes(),
      "GET /api/internal/auth/session": () => Response.json(session(signedIn ? user : null)),
      "POST /api/internal/auth/login": () => {
        signedIn = true;
        return Response.json({ status: "ok", user });
      },
    });

    await renderRoute("/login?next=%2Fo%2Facme");
    const email = await screen.findByLabelText("Email");
    expect(email).toHaveAttribute("autocomplete", "email");
    await fillAndSubmit();

    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(
      screen.getByText("Acme Accounting", { selector: "[data-slot=card-title]" }),
    ).toBeInTheDocument();
    const [login] = api.find("POST", "/api/internal/auth/login");
    expect(login?.headers.get("X-CSRF-Token")).toBe("csrf-from-session");
    expect(await login?.json()).toEqual({
      email: "ada@example.com",
      password: "correct horse battery",
    });
  });

  it("asks for the second factor and accepts a recovery code", async () => {
    const api = mockApi({
      ...anonymousRoutes(),
      "POST /api/internal/auth/login": { status: "totp_required", user: null },
      "POST /api/internal/auth/login/totp": apiError("invalid_totp", "That code didn't work.", 401),
    });
    await renderRoute("/login");
    await fillAndSubmit();

    expect(await screen.findByText("Two-factor authentication")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Authentication code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That code didn't work.");

    await userEvent.click(screen.getByRole("button", { name: "Use a recovery code instead" }));
    await userEvent.type(screen.getByLabelText("Recovery code"), "abcde-fghjk");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    await waitFor(() => {
      expect(api.find("POST", "/api/internal/auth/login/totp")).toHaveLength(2);
    });
    const second = api.find("POST", "/api/internal/auth/login/totp")[1];
    expect(await second?.json()).toEqual({ recovery_code: "abcde-fghjk" });
  });

  it("shows API errors and offers to resend the confirmation email", async () => {
    const api = mockApi({
      ...anonymousRoutes(),
      "POST /api/internal/auth/login": apiError(
        "email_not_verified",
        "Confirm your email address first.",
        403,
      ),
      "POST /api/internal/auth/verify-email/resend": Response.json(
        { status: "accepted" },
        { status: 202 },
      ),
    });
    await renderRoute("/login");
    await fillAndSubmit();
    expect(await screen.findByRole("alert")).toHaveTextContent("Confirm your email address first.");
    await userEvent.click(screen.getByRole("button", { name: "Resend confirmation email" }));
    expect(await screen.findByRole("status")).toHaveTextContent("We sent a new confirmation link");
    expect(await api.find("POST", "/api/internal/auth/verify-email/resend")[0]?.json()).toEqual({
      email: "ada@example.com",
    });
  });

  it("offers configured single sign-on providers and explains their errors", async () => {
    mockApi(anonymousRoutes());
    await renderRoute("/login?next=%2Fo%2Facme#error=oidc_account_exists");
    const button = await screen.findByRole("link", { name: "Continue with Google" });
    expect(button).toHaveAttribute("href", "/api/internal/auth/oidc/google/start?next=%2Fo%2Facme");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "An account with this email already exists",
    );
  });

  it("continues with the second factor after single sign-on", async () => {
    mockApi(anonymousRoutes());
    await renderRoute("/login#step=totp");
    expect(await screen.findByLabelText("Authentication code")).toBeInTheDocument();
  });
});
