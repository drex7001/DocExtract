import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type {
  LibraryTemplate,
  LibraryTemplateDetail,
  TemplateCompileResult,
  TemplateDefinition,
  TemplateTestRun,
} from "@/api/client";

import { DOC_ID, definition, page, passingValidation, summary } from "./fixtures";
import {
  acme,
  apiError,
  mockApi,
  REVIEWER_PERMISSIONS,
  renderRoute,
  signedInRoutes,
} from "./render";

function entry(overrides: Partial<LibraryTemplate>): LibraryTemplate {
  return {
    key: "invoice",
    name: "Invoice",
    document_type: "invoice",
    description: "A supplier invoice requesting payment.",
    built_in: true,
    version: 1,
    versions: [1],
    has_draft: false,
    draft_updated_at: null,
    archived: false,
    field_count: 21,
    is_org_default: true,
    classify_candidate: true,
    replaces_built_in: false,
    replaced: false,
    updated_at: "2026-09-29T10:00:00Z",
    ...overrides,
  };
}

const library: LibraryTemplate[] = [
  entry({
    key: "bill_of_lading",
    name: "Bill of lading",
    document_type: "bill_of_lading",
    built_in: false,
    version: 1,
    has_draft: true,
    field_count: 7,
    is_org_default: false,
  }),
  entry({}),
  entry({
    key: "receipt",
    name: "Receipt",
    document_type: "receipt",
    description: "A till receipt.",
    is_org_default: false,
    field_count: 20,
  }),
];

const draftDefinition: TemplateDefinition = {
  ...definition,
  name: "Bill of lading",
  document_type: "bill_of_lading",
  rules: [
    {
      id: "totals",
      type: "add_equals",
      severity: "error",
      operands: ["subtotal"],
      target: "total",
      tolerance: "0.02",
    },
  ],
};

function detailOf(overrides: Partial<LibraryTemplateDetail> = {}): LibraryTemplateDetail {
  const base = library[0] as LibraryTemplate;
  return {
    ...base,
    published: {
      version: 1,
      published_at: "2026-09-29T10:00:00Z",
      published_by: "Ada Lovelace",
      definition: { ...draftDefinition, rules: [] },
      schema: { type: "object" },
    },
    draft: {
      version: 2,
      revision: 3,
      updated_at: "2026-09-30T10:00:00Z",
      updated_by: "Ada Lovelace",
      definition: draftDefinition,
      schema: { type: "object" },
    },
    history: [{ version: 1, published_at: "2026-09-29T10:00:00Z", published_by: "Ada Lovelace" }],
    ...overrides,
  };
}

const valid: TemplateCompileResult = {
  valid: true,
  problems: [],
  schema: { type: "object", properties: { invoice_number: { type: ["string", "null"] } } },
  field_count: 10,
};

const BOL = "/api/internal/org/templates/bill_of_lading";

function builderRoutes(overrides: Record<string, unknown> = {}) {
  return signedInRoutes({
    "GET /api/internal/org/templates": library,
    [`GET ${BOL}`]: detailOf(),
    "POST /api/internal/org/templates/compile": valid,
    [`GET ${BOL}/tests`]: [],
    ...overrides,
  });
}

describe("templates library", () => {
  it("lists the organization's templates and the built-in gallery", async () => {
    mockApi(builderRoutes());
    await renderRoute("/o/acme/templates");
    const own = await screen.findByRole("link", { name: "Bill of lading" });
    expect(own).toHaveAttribute("href", "/o/acme/templates/bill_of_lading");
    expect(screen.getByText("v1 · draft pending")).toBeInTheDocument();
    const gallery = screen.getByRole("region", { name: "Built-in templates" });
    expect(within(gallery).getByText("A till receipt.")).toBeInTheDocument();
    expect(within(gallery).getAllByRole("button", { name: /Duplicate/ })).toHaveLength(2);
    expect(within(gallery).getByText("Default")).toBeInTheDocument();
  });

  it("creates a template from scratch and opens the builder", async () => {
    const created = detailOf({
      key: "packing_list",
      name: "Packing list",
      version: null,
      versions: [],
      published: null,
      history: [],
    });
    const api = mockApi(
      builderRoutes({
        "POST /api/internal/org/templates": Response.json(created, { status: 201 }),
        "GET /api/internal/org/templates/packing_list": created,
        "GET /api/internal/org/templates/packing_list/tests": [],
      }),
    );
    await renderRoute("/o/acme/templates");
    await userEvent.click(await screen.findByRole("button", { name: "New template" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Name"), "Packing list");
    expect(within(dialog).getByLabelText("Key")).toHaveValue("packing_list");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create draft" }));
    await waitFor(() => {
      expect(api.find("POST", "/api/internal/org/templates")).toHaveLength(1);
    });
    const body = (await api.find("POST", "/api/internal/org/templates")[0]?.json()) as {
      key: string;
      definition: TemplateDefinition;
    };
    expect(body.key).toBe("packing_list");
    expect(body.definition.name).toBe("Packing list");
    expect(body.definition.document_type).toBe("packing_list");
    expect(await screen.findByRole("heading", { name: "Bill of lading" })).toBeInTheDocument();
  });

  it("duplicates a built-in under a new key", async () => {
    const api = mockApi(
      builderRoutes({
        "POST /api/internal/org/templates": apiError(
          "template_key_taken",
          "The organization already has a template `receipt_custom`.",
          409,
        ),
      }),
    );
    await renderRoute("/o/acme/templates");
    const gallery = await screen.findByRole("region", { name: "Built-in templates" });
    await userEvent.click(
      (await within(gallery).findAllByRole("button", { name: /Duplicate/ }))[1] as HTMLElement,
    );
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText("Name")).toHaveValue("Receipt (custom)");
    expect(within(dialog).getByLabelText("Key")).toHaveValue("receipt_custom");
    expect(within(dialog).getByLabelText("Start from")).toHaveValue("builtin:receipt");
    await userEvent.clear(within(dialog).getByLabelText("Key"));
    await userEvent.type(within(dialog).getByLabelText("Key"), "receipt");
    expect(within(dialog).getByText(/replaces the built-in/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Create draft" }));
    expect(await within(dialog).findByText(/already has a template/)).toBeInTheDocument();
    const body = (await api.find("POST", "/api/internal/org/templates")[0]?.json()) as object;
    expect(body).toEqual({
      key: "receipt",
      name: "Receipt (custom)",
      copy_of: { key: "receipt", built_in: true },
    });
  });

  it("is read-only for reviewers", async () => {
    mockApi(
      builderRoutes({
        "GET /api/internal/org": { ...acme, role: "reviewer", permissions: REVIEWER_PERMISSIONS },
      }),
    );
    await renderRoute("/o/acme/templates");
    await screen.findByRole("link", { name: "Bill of lading" });
    expect(screen.queryByRole("button", { name: "New template" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Duplicate/ })).not.toBeInTheDocument();
  });
});

describe("template builder", () => {
  it("edits fields and rules, checks them live and saves the draft", async () => {
    const api = mockApi(
      builderRoutes({
        [`PUT ${BOL}/draft`]: async (request: Request) => {
          const body = (await request.json()) as { definition: TemplateDefinition };
          return Response.json(
            detailOf({
              draft: {
                ...(detailOf().draft as NonNullable<LibraryTemplateDetail["draft"]>),
                revision: 4,
                definition: body.definition,
              },
            }),
          );
        },
      }),
    );
    await renderRoute("/o/acme/templates/bill_of_lading");
    expect(await screen.findByRole("heading", { name: "Bill of lading" })).toBeInTheDocument();
    expect(await screen.findByText(/Valid · 10 fields/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled(); // nothing changed

    const key = screen.getByLabelText("Key of invoice_number");
    await userEvent.clear(key);
    await userEvent.type(key, "bol_number");
    await userEvent.selectOptions(screen.getByLabelText("Type of vendor.tax_id"), "enum");
    expect(screen.getByLabelText("Allowed values of vendor.tax_id")).toHaveValue(
      "option_a\noption_b",
    );
    await userEvent.click(screen.getByRole("button", { name: "Add field to line_items[]" }));
    expect(screen.getByLabelText("Key of line_items[].new_field")).toBeInTheDocument();
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /Rules/ }));
    expect(screen.getByLabelText("Operand 1 of rule totals")).toHaveValue("subtotal");
    await userEvent.selectOptions(screen.getByLabelText("New rule"), "date_order");
    await userEvent.click(screen.getByRole("button", { name: "Add rule" }));
    expect(screen.getByRole("listitem", { name: "Rule date_order" })).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
    });
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    await waitFor(() => {
      expect(api.find("PUT", `${BOL}/draft`)).toHaveLength(1);
    });
    const body = (await api.find("PUT", `${BOL}/draft`)[0]?.json()) as {
      definition: TemplateDefinition;
      revision: number;
    };
    expect(body.revision).toBe(3);
    expect(body.definition.fields[0]?.key).toBe("bol_number");
    expect(body.definition.fields[3]?.fields?.[1]).toMatchObject({
      key: "tax_id",
      type: "enum",
      values: ["option_a", "option_b"],
    });
    expect(body.definition.rules?.map((rule) => rule.type)).toEqual(["add_equals", "date_order"]);
    const tolerance = body.definition.rules?.[0];
    expect(tolerance && "tolerance" in tolerance ? tolerance.tolerance : null).toBe("0.02"); // a string (D-017)
    expect(await screen.findByText(/Draft saved/)).toBeInTheDocument();
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("shows the server's problems where they are and blocks saving", async () => {
    const problems: TemplateCompileResult = {
      valid: false,
      problems: [
        { path: "fields[3].fields[1].key", message: "String should match pattern" },
        { path: "rules[0].target", message: "rule totals: no field 'total'" },
      ],
      schema: null,
      field_count: null,
    };
    mockApi(builderRoutes({ "POST /api/internal/org/templates/compile": problems }));
    await renderRoute("/o/acme/templates/bill_of_lading");
    const summary = await screen.findByRole("alert", { name: "Template problems" });
    expect(within(summary).getByText(/2 problems/)).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Problems of vendor.tax_id" })).toHaveTextContent(
      "String should match pattern",
    );
    await userEvent.click(screen.getByRole("tab", { name: /Rules/ }));
    expect(screen.getByRole("list", { name: "Problems of rule totals" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Publish" })).toBeDisabled();
    await userEvent.click(screen.getByRole("tab", { name: "Schema" }));
    expect(screen.getByText(/appears once the template is valid/)).toBeInTheDocument();
  });

  it("publishes the saved draft", async () => {
    const published = detailOf({ version: 2, versions: [2, 1], has_draft: false, draft: null });
    const api = mockApi(builderRoutes({ [`POST ${BOL}/publish`]: published }));
    await renderRoute("/o/acme/templates/bill_of_lading");
    await screen.findByText(/Valid/);
    await userEvent.click(screen.getByRole("button", { name: "Publish" }));
    const dialog = await screen.findByRole("dialog", { name: "Publish version 2" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Publish" }));
    expect(await screen.findByText(/Version 2 published/)).toBeInTheDocument();
    expect(api.find("PUT", `${BOL}/draft`)).toHaveLength(0); // nothing unsaved
    expect(await api.find("POST", `${BOL}/publish`)[0]?.json()).toEqual({ revision: 3 });
  });

  it("offers to reload when someone else changed the draft", async () => {
    mockApi(
      builderRoutes({
        [`PUT ${BOL}/draft`]: apiError(
          "draft_conflict",
          "The draft changed since you opened it.",
          409,
        ),
      }),
    );
    await renderRoute("/o/acme/templates/bill_of_lading");
    await screen.findByText(/Valid/);
    await userEvent.click(screen.getByRole("tab", { name: "Settings" }));
    await userEvent.type(screen.getByLabelText("Description"), "Shipping documents.");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
    });
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText(/someone else saved/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reload" }));
    expect(await screen.findByText(/Reloaded the latest draft/)).toBeInTheDocument();
    expect(screen.getByLabelText("Description")).toHaveValue("");
  });

  it("shows built-ins read-only with a way to duplicate them", async () => {
    mockApi(
      builderRoutes({
        "GET /api/internal/org/templates/receipt": {
          ...detailOf(),
          ...(library[2] as LibraryTemplate),
          draft: null,
        },
      }),
    );
    await renderRoute("/o/acme/templates/receipt?builtIn=true");
    expect(await screen.findByText(/Built-in templates are read-only/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Duplicate to customize" })).toBeInTheDocument();
    expect(screen.getByLabelText("Key of invoice_number")).toBeDisabled();
    expect(screen.queryByRole("tab", { name: "Test on sample" })).not.toBeInTheDocument();
  });

  it("tests the definition in the editor on a sample document", async () => {
    const queued: TemplateTestRun = {
      id: "tst_01J00000000000000000000001",
      status: "queued",
      document: { id: DOC_ID, file_name: "sentinel-0912.pdf", pages: 1 },
      created_at: "2026-09-30T10:00:00Z",
      started_at: null,
      finished_at: null,
      created_by: "Ada Lovelace",
      pages: 1,
      billed_pages: 1,
      input_route: null,
      provider: null,
      model: null,
      fallback_depth: null,
      escalated: false,
      review_reasons: [],
      data: null,
      validation: null,
      definition: draftDefinition,
      error: null,
      purged: false,
    };
    const done: TemplateTestRun = {
      ...queued,
      status: "completed",
      provider: "openai",
      model: "gpt-6-luna",
      input_route: "text",
      finished_at: "2026-09-30T10:00:09Z",
      data: { invoice_number: "BOL-77", total: "165.20" },
      validation: passingValidation,
    };
    const api = mockApi(
      builderRoutes({
        "GET /api/internal/extractions": page([summary]),
        [`POST ${BOL}/tests`]: Response.json(queued, { status: 202 }),
        [`GET ${BOL}/tests`]: [done],
      }),
    );
    await renderRoute("/o/acme/templates/bill_of_lading?tab=test");
    await userEvent.click(await screen.findByRole("radio", { name: /sentinel-0912.pdf/ }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Run test" })).toBeEnabled();
    });
    await userEvent.click(screen.getByRole("button", { name: "Run test" }));
    const dialog = await screen.findByRole("dialog", { name: "Run a test" });
    expect(within(dialog).getByText(/charged like a re-run/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Run test" }));
    await waitFor(() => {
      expect(api.find("POST", `${BOL}/tests`)).toHaveLength(1);
    });
    const body = (await api.find("POST", `${BOL}/tests`)[0]?.json()) as {
      document: string;
      definition: TemplateDefinition;
    };
    expect(body.document).toBe(DOC_ID);
    expect(body.definition.name).toBe("Bill of lading");
    const result = await screen.findByLabelText("Test result");
    expect(within(result).getByText(/Extracting with the tested definition/)).toBeInTheDocument();
    // The list is polled while a test runs (every 2 s).
    expect(await screen.findByDisplayValue("BOL-77", {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByText("All checks pass")).toBeInTheDocument();
  }, 15_000);
});
