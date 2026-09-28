import { screen, waitFor } from "@testing-library/react";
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

describe("signed-in routing and the app shell", () => {
  it("sends signed-out visitors to the login page, remembering where they were going", async () => {
    mockApi({ "GET /api/internal/meta": meta, "GET /api/internal/auth/session": session(null) });
    const { router } = await renderRoute("/o/acme");
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
    expect(router.state.location.search).toEqual({ next: "/o/acme" });
  });

  it("opens the first organization's overview from /", async () => {
    const api = mockApi(signedInRoutes());
    const { router } = await renderRoute("/");
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/o/acme");
    expect(await screen.findByText("Self-hosted")).toBeInTheDocument();
    expect(screen.getByText("community · v0.1.0")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Ada Lovelace/ })).toHaveAttribute("href", "/account");
    expect(await screen.findByRole("combobox", { name: "Organization" })).toHaveValue("acme");
    const [orgCall] = api.find("GET", "/api/internal/org");
    expect(orgCall?.headers.get("X-DocExtract-Org")).toBe("acme");
    expect(localStorage.getItem("docextract.lastOrg")).toBe("acme");
  });

  it("prefers the organization used last", async () => {
    localStorage.setItem("docextract.lastOrg", "beta");
    mockApi(
      signedInRoutes({
        "GET /api/internal/orgs": [
          { id: acme.id, slug: "acme", name: "Acme", role: "owner" },
          { id: acme.id, slug: "beta", name: "Beta", role: "reviewer" },
        ],
        "GET /api/internal/org": (request: Request) =>
          Response.json({
            ...acme,
            slug: request.headers.get("X-DocExtract-Org"),
            name: "Beta",
            role: "reviewer",
          }),
      }),
    );
    const { router } = await renderRoute("/");
    await screen.findByRole("heading", { name: "Overview" });
    expect(router.state.location.pathname).toBe("/o/beta");
  });

  it("sends a user without an organization to onboarding and creates one", async () => {
    let orgs: unknown[] = [];
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/orgs": () => Response.json(orgs),
        "POST /api/internal/orgs": () => {
          orgs = [{ id: acme.id, slug: "acme", name: "Acme Accounting", role: "owner" }];
          return Response.json(orgs[0], { status: 201 });
        },
      }),
    );
    const { router } = await renderRoute("/");
    await userEvent.type(await screen.findByLabelText("Organization name"), "Acme Accounting");
    await userEvent.click(screen.getByRole("button", { name: "Create organization" }));
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/o/acme");
    expect(await api.find("POST", "/api/internal/orgs")[0]?.json()).toEqual({
      name: "Acme Accounting",
    });
  });

  it("shows not-found for an organization the user doesn't belong to", async () => {
    mockApi(
      signedInRoutes({
        "GET /api/internal/org": apiError("not_found", "Organization not found.", 404),
      }),
    );
    await renderRoute("/o/someone-else");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });

  it("signs out", async () => {
    let signedIn = true;
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/auth/session": () => Response.json(session(signedIn ? user : null)),
        "POST /api/internal/auth/logout": () => {
          signedIn = false;
          return Response.json({ status: "ok" });
        },
      }),
    );
    const { router } = await renderRoute("/o/acme");
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/login");
    });
    expect(api.find("POST", "/api/internal/auth/logout")[0]?.headers.get("X-CSRF-Token")).toBe(
      "csrf-from-session",
    );
  });

  it("renders a not-found page for unknown routes", async () => {
    mockApi(signedInRoutes());
    await renderRoute("/does-not-exist");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });
});
