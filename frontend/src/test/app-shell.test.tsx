import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { jsonResponse, renderRoute } from "./render";

const meta = {
  name: "DocExtract",
  version: "0.1.0",
  edition: "community",
  deployment_mode: "selfhost",
  plugins: ["ee"],
};

describe("app shell", () => {
  it("shows the overview with instance facts from the generated API client", async () => {
    const fetchMock = vi.fn((_request: Request) => Promise.resolve(jsonResponse(meta)));
    vi.stubGlobal("fetch", fetchMock);

    await renderRoute("/");

    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(await screen.findByText("Self-hosted")).toBeInTheDocument();
    expect(screen.getByText("ee")).toBeInTheDocument();
    expect(screen.getByText("community · v0.1.0")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Overview" })).toHaveAttribute("href", "/");

    const request = fetchMock.mock.calls[0]?.[0];
    expect(request && new URL(request.url).pathname).toBe("/api/internal/meta");
  });

  it("reports the API error message from the error envelope", async () => {
    vi.stubGlobal("fetch", () =>
      Promise.resolve(jsonResponse({ error: { code: "internal_error", message: "boom" } }, 500)),
    );

    await renderRoute("/");

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not reach the API: boom");
  });

  it("renders a not-found page for unknown routes", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(jsonResponse(meta)));

    await renderRoute("/does-not-exist");

    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });
});
