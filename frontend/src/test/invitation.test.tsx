import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  acme,
  apiError,
  meta,
  mockApi,
  renderRoute,
  session,
  signedInRoutes,
  user,
} from "./render";

const preview = {
  organization_name: "Acme Accounting",
  email: "new@example.com",
  role: "reviewer",
  invited_by: "Olive Owner",
  expires_at: "2026-10-05T12:00:00Z",
  account_exists: false,
};

describe("accepting an invitation", () => {
  it("creates an account from the link and opens the organization", async () => {
    let signedIn = false;
    const api = mockApi({
      ...signedInRoutes(),
      "GET /api/internal/meta": meta,
      "GET /api/internal/auth/session": () =>
        Response.json(session(signedIn ? { ...user, email: "new@example.com" } : null)),
      "POST /api/internal/invitations/inspect": preview,
      "POST /api/internal/invitations/accept-new": () => {
        signedIn = true;
        return Response.json({
          organization: { id: acme.id, slug: "acme", name: acme.name, role: "reviewer" },
          user: { ...user, email: "new@example.com" },
        });
      },
    });
    const { router } = await renderRoute("/invitations/accept#token=inv-tok");
    expect(await screen.findByText(/Olive Owner invited you/)).toBeInTheDocument();
    expect(screen.getByLabelText("Email")).toHaveValue("new@example.com");
    await userEvent.type(screen.getByLabelText("Your name"), "Nia");
    await userEvent.type(screen.getByLabelText("Choose a password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Create account and join" }));

    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/o/acme");
    expect(await api.find("POST", "/api/internal/invitations/accept-new")[0]?.json()).toEqual({
      token: "inv-tok",
      name: "Nia",
      password: "correct horse battery",
    });
    expect(sessionStorage.getItem("docextract.pendingInvitation")).toBeNull();
  });

  it("asks existing users to sign in and keeps the token for afterwards", async () => {
    mockApi({
      "GET /api/internal/meta": meta,
      "GET /api/internal/auth/session": session(null),
      "POST /api/internal/invitations/inspect": { ...preview, account_exists: true },
    });
    await renderRoute("/invitations/accept#token=inv-tok");
    const signIn = await screen.findByRole("link", { name: "Sign in" });
    expect(signIn).toHaveAttribute("href", "/login?next=%2Finvitations%2Faccept");
    expect(sessionStorage.getItem("docextract.pendingInvitation")).toBe("inv-tok");
  });

  it("warns when signed in as someone else", async () => {
    mockApi({
      "GET /api/internal/meta": meta,
      "GET /api/internal/auth/session": session(user),
      "POST /api/internal/invitations/inspect": preview,
    });
    await renderRoute("/invitations/accept#token=inv-tok");
    expect(await screen.findByText(/but you're signed in as/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out and switch account" })).toBeInTheDocument();
  });

  it("explains invalid links", async () => {
    mockApi({
      "GET /api/internal/meta": meta,
      "GET /api/internal/auth/session": session(null),
      "POST /api/internal/invitations/inspect": apiError(
        "invalid_token",
        "This invitation has expired.",
      ),
    });
    await renderRoute("/invitations/accept#token=old");
    expect(await screen.findByRole("alert")).toHaveTextContent("This invitation has expired.");
  });
});
