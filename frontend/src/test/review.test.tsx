import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { ResultOut } from "@/api/client";

import {
  definition,
  detail,
  DOC_ID,
  files,
  machineData,
  NEXT_ID,
  page,
  passingValidation,
  summary,
  templates,
} from "./fixtures";
import { acme, mockApi, renderRoute, REVIEWER_PERMISSIONS, signedInRoutes } from "./render";

const DETAIL = `/api/internal/extractions/${DOC_ID}`;

function reviewRoutes(overrides: Record<string, unknown> = {}) {
  return signedInRoutes({
    [`GET ${DETAIL}`]: detail(),
    [`GET ${DETAIL}/files`]: files,
    [`GET ${DETAIL}/activity`]: { events: [] },
    "GET /api/internal/templates": templates,
    ...overrides,
  });
}

describe("document review", () => {
  it("edits the generated form with exact decimals, validates live on the server, saves and approves", async () => {
    const corrected: ResultOut = {
      id: "res_corrected",
      run: 1,
      kind: "corrected",
      data: { ...machineData, total: "318.00" },
      validation: passingValidation,
      provider: null,
      model: null,
      fallback_depth: null,
      created_at: "2026-09-28T10:30:00Z",
      created_by: "Ada Lovelace",
    };
    const api = mockApi(
      reviewRoutes({
        "POST /api/internal/validate": async (request: Request) => {
          const body = (await request.json()) as { data: Record<string, unknown> };
          return Response.json({ problems: [], data: body.data, validation: passingValidation });
        },
        [`PUT ${DETAIL}/correction`]: detail({ result: corrected }),
        [`POST ${DETAIL}/approve`]: detail({
          result: corrected,
          status: "approved",
          approved_by: "Ada Lovelace",
          approved_at: "2026-09-28T11:00:00Z",
        }),
      }),
    );
    await renderRoute(`/o/acme/documents/${DOC_ID}`);

    expect(await screen.findByRole("heading", { name: "sentinel-0912.pdf" })).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: "Page 1" })).toHaveAttribute(
      "src",
      "/files/page-1-token",
    );
    const total = screen.getByLabelText(/^Total/);
    expect(total).toHaveValue("0");
    expect(total).toHaveAttribute("aria-invalid", "true");
    // in the checks panel and under the field itself
    expect(screen.getAllByText("subtotal + tax_total = 318.00 but total is 0")).toHaveLength(2);
    expect(screen.getByLabelText("Amount, row 1")).toHaveValue("170.00");
    expect(screen.getByLabelText("Quantity, row 2")).toHaveValue("1");
    expect(screen.getByText("1 error, 0 warnings")).toBeInTheDocument();

    await userEvent.clear(total);
    await userEvent.type(total, "318.00");
    expect(await screen.findByText("All checks pass")).toBeInTheDocument();
    const checked = api.find("POST", "/api/internal/validate").at(-1);
    const validateBody = (await checked?.json()) as {
      template: string;
      version: number;
      data: Record<string, unknown>;
    };
    expect(validateBody.template).toBe("invoice");
    expect(validateBody.version).toBe(1);
    expect(validateBody.data.total).toBe("318.00");
    expect(checked?.headers.get("X-DocExtract-Org")).toBe("acme");
    expect(checked?.headers.get("X-CSRF-Token")).toBe("csrf-from-session");

    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/Corrections saved by Ada Lovelace/)).toBeInTheDocument();
    const saved = (await api.find("PUT", `${DETAIL}/correction`)[0]?.json()) as {
      data: Record<string, unknown>;
    };
    // Money never becomes a JS number (D-017); objects follow the definition order.
    expect(Object.keys(saved.data)).toEqual(definition.fields.map((field) => field.key));
    expect(saved.data.total).toBe("318.00");
    expect(saved.data.subtotal).toBe("300.00");
    expect(saved.data.line_items).toEqual(machineData.line_items);

    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(await screen.findByText(/Approved by Ada Lovelace/)).toBeInTheDocument();
    expect(await api.find("POST", `${DETAIL}/approve`)[0]?.json()).toEqual({ data: null });
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("adds and removes line items and approves the edits in one step", async () => {
    const api = mockApi(
      reviewRoutes({
        "POST /api/internal/validate": { problems: [], data: null, validation: passingValidation },
        [`POST ${DETAIL}/approve`]: detail({ status: "approved" }),
      }),
    );
    await renderRoute(`/o/acme/documents/${DOC_ID}`);
    await screen.findByLabelText("Amount, row 2");
    await userEvent.click(screen.getByRole("button", { name: "Remove row 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Add row" }));
    await userEvent.type(screen.getByLabelText("Description, row 2"), "Freight");
    await userEvent.type(screen.getByLabelText("Amount, row 2"), "12.50");
    await userEvent.click(screen.getByRole("button", { name: "Save and approve" }));
    await waitFor(() => {
      expect(api.find("POST", `${DETAIL}/approve`)).toHaveLength(1);
    });
    const body = (await api.find("POST", `${DETAIL}/approve`)[0]?.json()) as {
      data: { line_items: unknown[] };
    };
    expect(body.data.line_items).toEqual([
      { description: "USB-C docking station", quantity: "1", amount: "130.00" },
      { description: "Freight", quantity: null, amount: "12.50" },
    ]);
  });

  it("works the review queue from the keyboard: E, A, J", async () => {
    const api = mockApi(
      reviewRoutes({
        "GET /api/internal/extractions": page([summary, { ...summary, id: NEXT_ID }]),
        [`POST ${DETAIL}/approve`]: detail({ status: "approved" }),
        [`GET /api/internal/extractions/${NEXT_ID}`]: detail({
          id: NEXT_ID,
          file_name: "next.pdf",
        }),
        [`GET /api/internal/extractions/${NEXT_ID}/files`]: files,
      }),
    );
    const { router } = await renderRoute(`/o/acme/documents/${DOC_ID}?queue=true`);
    expect(await screen.findByText(/1 of 2/)).toBeInTheDocument();

    await userEvent.keyboard("e");
    expect(screen.getByLabelText(/^Total/)).toHaveFocus();
    await userEvent.keyboard("a"); // typing in the field: not a shortcut
    expect(screen.getByLabelText(/^Total/)).toHaveValue("0a");
    await userEvent.keyboard("{Backspace}{Escape}");
    expect(screen.getByLabelText(/^Total/)).not.toHaveFocus();

    await userEvent.keyboard("a");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/o/acme/documents/${NEXT_ID}`);
    });
    expect(api.find("POST", `${DETAIL}/approve`)).toHaveLength(1);
    expect(await screen.findByRole("heading", { name: "next.pdf" })).toBeInTheDocument();
    const [queue] = api.find("GET", "/api/internal/extractions");
    const query = new URL(queue?.url ?? "").searchParams;
    expect(query.getAll("status")).toEqual(["needs_review"]);
    expect(query.get("order")).toBe("oldest");

    await userEvent.keyboard("k");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/o/acme/documents/${DOC_ID}`);
    });
    expect(await screen.findByRole("heading", { name: "sentinel-0912.pdf" })).toBeInTheDocument();
  });

  it("re-runs with another version on the escalate route", async () => {
    const api = mockApi(
      reviewRoutes({
        [`POST ${DETAIL}/rerun`]: detail({ status: "queued", run: 2, result: null, machine: null }),
      }),
    );
    await renderRoute(`/o/acme/documents/${DOC_ID}`);
    await userEvent.click(await screen.findByRole("button", { name: "Re-run" }));
    const dialog = await screen.findByRole("dialog", { name: "Re-run extraction" });
    expect(within(dialog).getByText(/charged again/)).toBeInTheDocument();
    await userEvent.selectOptions(within(dialog).getByLabelText("Version"), "v1");
    await userEvent.click(within(dialog).getByLabelText(/Stronger models/));
    await userEvent.click(within(dialog).getByRole("button", { name: "Re-run" }));
    expect(await screen.findByText(/Queued… this page updates by itself/)).toBeInTheDocument();
    expect(await api.find("POST", `${DETAIL}/rerun`)[0]?.json()).toEqual({
      template: "invoice",
      version: 1,
      route: "escalate",
    });
  });

  it("shows the changes between versions and the JSON as the API returns it", async () => {
    mockApi(
      reviewRoutes({
        "POST /api/internal/validate": { problems: [], data: null, validation: passingValidation },
      }),
    );
    await renderRoute(`/o/acme/documents/${DOC_ID}`);
    const total = await screen.findByLabelText(/^Total/);
    await userEvent.clear(total);
    await userEvent.type(total, "318.00");

    await userEvent.click(screen.getByRole("tab", { name: "Changes" }));
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Unsaved edits")).toBeInTheDocument();
    const row = within(table).getByText("total").closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("318.00")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const json = await screen.findByText(/"invoice_number"/);
    expect(json.textContent).toContain('"total": 318.00');
    expect(json.textContent).toContain('"amount": 170.00');
    expect(json.textContent).toContain('"invoice_date": "2026-09-12"');
  });

  it("deletes after confirmation; reviewers can't delete", async () => {
    const api = mockApi(
      reviewRoutes({
        [`DELETE ${DETAIL}`]: { status: "ok" },
        "GET /api/internal/extractions": page([]),
      }),
    );
    const { router } = await renderRoute(`/o/acme/documents/${DOC_ID}`);
    await userEvent.click(await screen.findByRole("button", { name: "Delete document" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete document" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/o/acme/documents");
    });
    expect(await screen.findByRole("heading", { name: "Documents" })).toBeInTheDocument();
    expect(api.find("DELETE", DETAIL)).toHaveLength(1);
  });

  it("hides delete from reviewers and explains failed and purged documents", async () => {
    mockApi(
      reviewRoutes({
        "GET /api/internal/org": { ...acme, role: "reviewer", permissions: REVIEWER_PERMISSIONS },
        [`GET ${DETAIL}`]: detail({
          status: "failed",
          result: null,
          machine: null,
          history: [],
          purged_at: "2026-10-28T10:00:00Z",
          rendered_pages: 0,
          error: { code: "pdf_encrypted", message: "The PDF is password-protected." },
        }),
        [`GET ${DETAIL}/files`]: { original: null, pages: [], expires_at: files.expires_at },
      }),
    );
    await renderRoute(`/o/acme/documents/${DOC_ID}`);
    expect(
      await screen.findByText(/The PDF is password-protected\. \(pdf_encrypted\)/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/removed on .* by the\s+organization's retention period/),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete document" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Re-run" })).not.toBeInTheDocument();
    expect(
      screen.getByText("The page images were removed by the retention period."),
    ).toBeInTheDocument();
  });
});
