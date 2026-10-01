import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { DOC_ID, files, page, summary, templates } from "./fixtures";
import {
  acme,
  apiError,
  meta,
  mockApi,
  recordUploads,
  overview,
  renderRoute,
  REVIEWER_PERMISSIONS,
  signedInRoutes,
} from "./render";

describe("overview and navigation", () => {
  it("shows this period's figures, the review queue and the 30-day trend", async () => {
    const api = mockApi(signedInRoutes());
    await renderRoute("/o/acme");
    expect(await screen.findByText("Documents this period")).toBeInTheDocument();
    expect(screen.getByText("77.5 %")).toBeInTheDocument(); // 31 of 40 auto-completed
    expect(screen.getByText("5.0 %")).toBeInTheDocument(); // 2 of 40 failed
    expect(screen.getByText("Unlimited on this instance")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Review queue (3)" })).toHaveAttribute(
      "href",
      "/o/acme/review",
    );
    expect(
      screen.getByRole("img", { name: "Documents per day, last 30 days" }),
    ).toBeInTheDocument();
    expect(api.find("GET", "/api/internal/org/overview")[0]?.headers.get("X-DocExtract-Org")).toBe(
      "acme",
    );
    expect(overview.trend).toHaveLength(30);
  });

  it("shows each role only the sections it may use", async () => {
    mockApi(
      signedInRoutes({
        "GET /api/internal/org": { ...acme, role: "reviewer", permissions: REVIEWER_PERMISSIONS },
      }),
    );
    await renderRoute("/o/acme");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    const links = within(nav)
      .getAllByRole("link")
      .map((link) => link.textContent);
    expect(links).toEqual([
      "Overview",
      "Documents",
      "Review queue",
      "Upload",
      "Templates",
      "Quality",
      "Usage",
      "Settings",
    ]);
  });

  it("warns while documents are answered by the Fake provider", async () => {
    mockApi(
      signedInRoutes({
        "GET /api/internal/meta": { ...meta, llm: { fake: true, escalate: false } },
      }),
    );
    await renderRoute("/o/acme");
    expect(await screen.findByText("No LLM provider is configured.")).toBeInTheDocument();
  });

  it("has no Fake-provider banner with a configured provider", async () => {
    mockApi(signedInRoutes());
    await renderRoute("/o/acme");
    await screen.findByText("Documents this period");
    expect(screen.queryByText("No LLM provider is configured.")).not.toBeInTheDocument();
  });
});

describe("documents", () => {
  it("filters through the URL, searches, pages and exports the selection", async () => {
    const second = { ...summary, id: "ext_01J00000000000000000000003", file_name: "other.pdf" };
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/templates": templates,
        "GET /api/internal/extractions": (request: Request) => {
          const cursor = new URL(request.url).searchParams.get("cursor");
          return Response.json(cursor ? page([second]) : page([summary], summary.id));
        },
        "POST /api/internal/extractions/export": () =>
          new Response("id,status\r\n", {
            headers: {
              "Content-Type": "text/csv",
              "Content-Disposition": 'attachment; filename="documents-20260928-100000.csv"',
            },
          }),
      }),
    );
    const createObjectURL = vi.fn(() => "blob:export");
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }));
    const { router } = await renderRoute("/o/acme/documents");
    expect(await screen.findByRole("link", { name: "sentinel-0912.pdf" })).toHaveAttribute(
      "href",
      `/o/acme/documents/${DOC_ID}`,
    );
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("link", { name: "other.pdf" })).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText("Status"), "needs_review");
    await userEvent.selectOptions(screen.getByLabelText("Template"), "invoice");
    await userEvent.type(screen.getByRole("textbox", { name: "Search" }), "SOS-7781{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        status: "needs_review",
        template: "invoice",
        q: "SOS-7781",
      });
    });
    const last = new URL(api.find("GET", "/api/internal/extractions").at(-1)?.url ?? "");
    expect(last.searchParams.getAll("status")).toEqual(["needs_review"]);
    expect(last.searchParams.get("template")).toBe("invoice");
    expect(last.searchParams.get("q")).toBe("SOS-7781");

    await userEvent.click(await screen.findByLabelText("Select sentinel-0912.pdf"));
    await userEvent.click(screen.getByRole("button", { name: "CSV" }));
    await waitFor(() => {
      expect(createObjectURL).toHaveBeenCalled();
    });
    expect(await api.find("POST", "/api/internal/extractions/export")[0]?.json()).toMatchObject({
      format: "csv",
      ids: [DOC_ID],
      filters: { status: ["needs_review"], template: "invoice", q: "SOS-7781" },
    });
  });

  it("explains an export that is too large", async () => {
    mockApi(
      signedInRoutes({
        "GET /api/internal/templates": templates,
        "GET /api/internal/extractions": page([summary]),
        "POST /api/internal/extractions/export": apiError(
          "invalid_request",
          "12000 documents match; an export holds at most 10000. Narrow the filters.",
        ),
      }),
    );
    await renderRoute("/o/acme/documents");
    await screen.findByRole("link", { name: "sentinel-0912.pdf" });
    await userEvent.click(screen.getByRole("button", { name: "XLSX" }));
    expect(await screen.findByText(/Narrow the filters/)).toBeInTheDocument();
  });

  it("lists the review queue oldest first and opens it from the keyboard", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/extractions": page([
          summary,
          { ...summary, id: "ext_01J00000000000000000000009", file_name: "b.pdf" },
        ]),
        [`GET /api/internal/extractions/${DOC_ID}`]: () => apiError("not_found", "gone", 404),
        "GET /api/internal/extractions/ext_01J00000000000000000000009": () =>
          apiError("not_found", "gone", 404),
        "GET /api/internal/extractions/ext_01J00000000000000000000009/files": files,
      }),
    );
    const { router } = await renderRoute("/o/acme/review");
    expect(await screen.findAllByText("Validation failed", { selector: "td" })).toHaveLength(2);
    const query = new URL(api.find("GET", "/api/internal/extractions")[0]?.url ?? "").searchParams;
    expect(query.get("order")).toBe("oldest");
    await userEvent.keyboard("j");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(
        "/o/acme/documents/ext_01J00000000000000000000009",
      );
    });
    expect(router.state.location.search).toEqual({ queue: true });
  });
});

describe("upload playground", () => {
  it("uploads a dropped file with the chosen template and shows its live status", async () => {
    let polls = 0;
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/templates": templates,
        "POST /api/internal/extractions": Response.json(
          { id: DOC_ID, status: "queued" },
          { status: 202 },
        ),
        [`GET /api/internal/extractions/${DOC_ID}`]: () => {
          polls += 1;
          return Response.json(
            polls === 1
              ? { ...summary, status: "processing", result: null }
              : {
                  ...summary,
                  status: "completed",
                  template_detail: null,
                  result: {
                    data: { total: "165.20" },
                    validation: { passed: true, checks: [], missing_required: [] },
                  },
                  error: null,
                },
          );
        },
      }),
    );
    recordUploads();
    await renderRoute("/o/acme/upload");
    await screen.findByRole("option", { name: "Receipt" });
    await userEvent.selectOptions(screen.getByLabelText("Template"), "receipt");
    await userEvent.type(screen.getByLabelText(/Metadata/), '{{"batch": "B-7"}');
    const file = new File(["%PDF-1.7"], "receipt.pdf", { type: "application/pdf" });
    await userEvent.upload(screen.getByLabelText("Files to upload"), file);

    expect(await screen.findByText("receipt.pdf")).toBeInTheDocument();
    await waitFor(() => {
      expect(api.find("POST", "/api/internal/extractions")).toHaveLength(1);
    });
    const [upload] = api.find("POST", "/api/internal/extractions");
    const form = await upload?.formData();
    expect(form?.get("template")).toBe("receipt");
    expect(form?.get("metadata")).toBe('{"batch": "B-7"}');
    expect(form?.get("file")).toBe("file:receipt.pdf");
    expect(upload?.headers.get("X-CSRF-Token")).toBe("csrf-from-session");
    expect(await screen.findByText("Processing")).toBeInTheDocument();
    expect(await screen.findByText("Completed", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute(
      "href",
      `/o/acme/documents/${DOC_ID}`,
    );
  });

  it("refuses metadata that isn't a JSON object before uploading", async () => {
    const api = mockApi(signedInRoutes({ "GET /api/internal/templates": templates }));
    await renderRoute("/o/acme/upload");
    await userEvent.type(await screen.findByLabelText(/Metadata/), "[[1, 2]");
    await userEvent.upload(
      screen.getByLabelText("Files to upload"),
      new File(["x"], "a.pdf", { type: "application/pdf" }),
    );
    expect(await screen.findByText(/Metadata must be a JSON object/)).toBeInTheDocument();
    expect(api.find("POST", "/api/internal/extractions")).toHaveLength(0);
  });
});
