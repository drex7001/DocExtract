import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { apiError, meta, mockApi, renderRoute, session } from "./render";

const anonymous = {
  "GET /api/internal/meta": meta,
  "GET /api/internal/auth/session": session(null),
};

describe("sign-up and email links", () => {
  it("registers and asks the user to check their inbox", async () => {
    const api = mockApi({
      ...anonymous,
      "POST /api/internal/auth/register": Response.json({ status: "accepted" }, { status: 202 }),
    });
    await renderRoute("/register");
    await userEvent.type(await screen.findByLabelText("Your name"), "Ada");
    await userEvent.type(screen.getByLabelText("Work email"), "ada@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("Check your email")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("ada@example.com");
    expect(await api.find("POST", "/api/internal/auth/register")[0]?.json()).toEqual({
      name: "Ada",
      email: "ada@example.com",
      password: "correct horse battery",
    });
  });

  it("shows the password policy error from the API", async () => {
    mockApi({
      ...anonymous,
      "POST /api/internal/auth/register": apiError("weak_password", "Use at least 10 characters."),
    });
    await renderRoute("/register");
    await userEvent.type(await screen.findByLabelText("Your name"), "Ada");
    await userEvent.type(screen.getByLabelText("Work email"), "ada@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "short");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Use at least 10 characters.");
  });

  it("confirms an email address from the token in the link fragment, once", async () => {
    const api = mockApi({
      ...anonymous,
      "POST /api/internal/auth/verify-email": { status: "ok" },
    });
    await renderRoute("/verify-email#token=tok-123");
    expect(
      await screen.findByText(
        "Your email address is confirmed. Sign in to set up your organization.",
      ),
    ).toBeInTheDocument();
    const calls = api.find("POST", "/api/internal/auth/verify-email");
    expect(calls).toHaveLength(1);
    expect(await calls[0]?.json()).toEqual({ token: "tok-123" });
  });

  it("resets a password with the token from the link", async () => {
    const api = mockApi({
      ...anonymous,
      "POST /api/internal/auth/password/reset": { status: "ok" },
    });
    await renderRoute("/reset-password#token=reset-tok");
    await userEvent.type(await screen.findByLabelText("New password"), "a new passphrase");
    await userEvent.type(screen.getByLabelText("Repeat the new password"), "a different one!");
    await userEvent.click(screen.getByRole("button", { name: "Save new password" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The passwords don't match.");

    await userEvent.clear(screen.getByLabelText("Repeat the new password"));
    await userEvent.type(screen.getByLabelText("Repeat the new password"), "a new passphrase");
    await userEvent.click(screen.getByRole("button", { name: "Save new password" }));
    expect(await screen.findByText("Password changed")).toBeInTheDocument();
    expect(await api.find("POST", "/api/internal/auth/password/reset")[0]?.json()).toEqual({
      token: "reset-tok",
      password: "a new passphrase",
    });
  });

  it("requests a reset link without revealing whether the account exists", async () => {
    mockApi({
      ...anonymous,
      "POST /api/internal/auth/password/forgot": Response.json(
        { status: "accepted" },
        { status: 202 },
      ),
    });
    await renderRoute("/forgot-password");
    await userEvent.type(await screen.findByLabelText("Email"), "who@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Send reset link" }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("If an account exists for that address");
    });
  });
});

describe("service status", () => {
  it("shows every component operational", async () => {
    mockApi({
      "GET /api/internal/status": {
        status: "operational",
        api: "operational",
        extraction: "operational",
        checked_at: "2026-10-02T12:00:00Z",
      },
    });
    await renderRoute("/status");
    expect(await screen.findByText("All systems operational")).toBeInTheDocument();
    expect(screen.getAllByText("Operational")).toHaveLength(2);
  });

  it("explains degraded extraction: uploads are queued, nothing is lost", async () => {
    mockApi({
      "GET /api/internal/status": {
        status: "degraded",
        api: "operational",
        extraction: "degraded",
        checked_at: "2026-10-02T12:00:00Z",
      },
    });
    await renderRoute("/status");
    expect(await screen.findByText("Degraded service")).toBeInTheDocument();
    expect(screen.getByText("Degraded")).toBeInTheDocument();
    expect(screen.getByText(/Uploads are accepted and queued/)).toBeInTheDocument();
  });
});
