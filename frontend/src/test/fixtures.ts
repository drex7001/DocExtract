import type {
  DocumentDetail,
  DocumentSummary,
  ResultOut,
  TemplateDefinition,
  TemplateSummary,
} from "@/api/client";

export const DOC_ID = "ext_01J00000000000000000000001";
export const NEXT_ID = "ext_01J00000000000000000000002";

export const definition: TemplateDefinition = {
  name: "Supplier invoice",
  document_type: "invoice",
  instructions: null,
  fields: [
    { key: "invoice_number", type: "string", required: true },
    { key: "invoice_date", type: "date", required: true },
    { key: "currency", type: "currency", required: false },
    {
      key: "vendor",
      type: "object",
      required: false,
      fields: [
        { key: "name", type: "string", required: false },
        { key: "tax_id", type: "string", required: false },
      ],
    },
    {
      key: "line_items",
      type: "array",
      required: false,
      items: {
        type: "object",
        fields: [
          { key: "description", type: "string", required: true },
          { key: "quantity", type: "number", required: false },
          { key: "amount", type: "money", required: true },
        ],
      },
    },
    { key: "subtotal", type: "money", required: false },
    { key: "total", type: "money", required: true },
  ],
  rules: [],
  review_policy: { require_review_on: ["validation_error", "missing_required"] },
};

export const machineData = {
  // JSONB order: the review screen puts it back in definition order
  total: "0",
  subtotal: "300.00",
  invoice_number: "SOS-7781",
  invoice_date: "2026-09-12",
  currency: "USD",
  vendor: { name: "Sentinel Office Supply", tax_id: null },
  line_items: [
    { description: "Ergonomic keyboard", quantity: "2", amount: "170.00" },
    { description: "USB-C docking station", quantity: "1", amount: "130.00" },
  ],
};

const failingValidation = {
  passed: false,
  checks: [
    { rule: "lines_sum", passed: true, skipped: false },
    {
      rule: "totals_add",
      passed: false,
      severity: "error" as const,
      field: "total",
      detail: "subtotal + tax_total = 318.00 but total is 0",
      skipped: false,
    },
  ],
  missing_required: [],
};

export const passingValidation = {
  passed: true,
  checks: [
    { rule: "lines_sum", passed: true, skipped: false },
    { rule: "totals_add", passed: true, skipped: false },
  ],
  missing_required: [],
};

function result(
  kind: ResultOut["kind"],
  data: Record<string, unknown>,
  extra: Partial<ResultOut> = {},
): ResultOut {
  return {
    id: `res_${kind}`,
    run: 1,
    kind,
    data,
    validation: kind === "raw" ? null : failingValidation,
    provider: kind === "corrected" ? null : "openai",
    model: kind === "corrected" ? null : "gpt-6-luna",
    fallback_depth: kind === "corrected" ? null : 0,
    created_at: "2026-09-28T10:00:09Z",
    created_by: null,
    ...extra,
  };
}

export const summary: DocumentSummary = {
  id: DOC_ID,
  status: "needs_review",
  template: { key: "invoice", name: "Supplier invoice", version: 1 },
  file_name: "sentinel-0912.pdf",
  file_mime: "application/pdf",
  file_size: 20480,
  pages: 1,
  source: "api",
  mode: "live",
  review_reasons: ["validation_failed"],
  failure_code: null,
  run: 1,
  created_at: "2026-09-28T10:00:00Z",
  completed_at: "2026-09-28T10:00:09Z",
  approved_at: null,
  purged_at: null,
};

export function detail(overrides: Partial<DocumentDetail> = {}): DocumentDetail {
  const validated = result("validated", machineData);
  return {
    ...summary,
    input_route: "text",
    rendered_pages: 1,
    llm_route: "extract",
    metadata: { batch: "B-7" },
    classification: null,
    uploaded_by: "API key ERP",
    approved_by: null,
    waiting_for_provider_since: null,
    template_detail: {
      key: "invoice",
      name: "Supplier invoice",
      document_type: "invoice",
      version: 1,
      built_in: true,
      definition,
    },
    result: validated,
    machine: validated,
    history: [validated, result("raw", machineData)],
    error: null,
    ...overrides,
  };
}

export const files = {
  original: { url: "/files/original-token" },
  pages: [{ number: 1, url: "/files/page-1-token" }],
  expires_at: "2026-09-28T10:05:00Z",
};

export const templates: TemplateSummary[] = [
  {
    key: "invoice",
    name: "Supplier invoice",
    document_type: "invoice",
    version: 2,
    versions: [2, 1],
    built_in: true,
    is_org_default: true,
  },
  {
    key: "receipt",
    name: "Receipt",
    document_type: "receipt",
    version: 1,
    versions: [1],
    built_in: false,
    is_org_default: false,
  },
];

export function page(items: DocumentSummary[], next: string | null = null) {
  return { data: items, has_more: next !== null, next_cursor: next };
}
