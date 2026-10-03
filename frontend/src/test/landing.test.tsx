import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { checkInvoice, formatDecimal, type InvoiceInput, parseDecimal } from "@/lib/invoice-checks";

import { meta, mockApi, renderRoute, session } from "./render";

const anonymous = {
  "GET /api/internal/meta": meta,
  "GET /api/internal/auth/session": session(null),
};

const invoice: InvoiceInput = {
  invoiceNumber: "HOS-2291",
  invoiceDate: "2026-09-14",
  dueDate: "2026-10-14",
  lines: [
    { description: "Paper", quantity: "10", unitPrice: "12.50", amount: "125.00" },
    { description: "Toner", quantity: "2", unitPrice: "64.00", amount: "128.00" },
    { description: "Delivery", quantity: "", unitPrice: "", amount: "15.00" },
  ],
  subtotal: "268.00",
  discount: "0.00",
  tax: "56.28",
  total: "324.28",
};

function failed(input: InvoiceInput) {
  return checkInvoice(input)
    .checks.filter((check) => !check.passed)
    .map((check) => `${check.rule}:${check.severity ?? ""}`);
}

describe("invoice checks (the landing page's playground)", () => {
  it("parses and prints exact decimals", () => {
    expect(parseDecimal("1,234.5")).toBe(12_345_000n);
    expect(parseDecimal("  ")).toBeNull();
    expect(parseDecimal("12.3.4")).toBe("invalid");
    expect(formatDecimal(parseDecimal("0.125") as bigint)).toBe("0.125");
    expect(formatDecimal(parseDecimal("-96") as bigint)).toBe("-96.00");
    expect(formatDecimal((parseDecimal("0.1") as bigint) + (parseDecimal("0.2") as bigint))).toBe(
      "0.30",
    );
  });

  it("passes a clean invoice and allows the 0.02 tolerance", () => {
    expect(checkInvoice(invoice).status).toBe("completed");
    expect(failed(invoice)).toEqual([]);
    expect(checkInvoice({ ...invoice, total: "324.30" }).status).toBe("completed");
    expect(checkInvoice({ ...invoice, total: "324.31" }).status).toBe("needs_review");
  });

  it("holds a misread line amount and points at the subtotal and the line", () => {
    const smudged = {
      ...invoice,
      lines: invoice.lines.map((line, i) => (i === 1 ? { ...line, amount: "123.00" } : line)),
    };
    const result = checkInvoice(smudged);
    expect(result.status).toBe("needs_review");
    expect(failed(smudged)).toEqual(["lines_sum:error", "line_amounts:warning"]);
    expect(result.marks).toMatchObject({ subtotal: "error", "lines.1.amount": "warning" });
    expect(result.checks[0]?.detail).toBe(
      "The lines add up to 263.00, but the subtotal says 268.00.",
    );
  });

  it("lets a warning through but holds errors, missing values and bad dates", () => {
    const price = {
      ...invoice,
      lines: invoice.lines.map((line, i) => (i === 1 ? { ...line, unitPrice: "46.00" } : line)),
    };
    expect(checkInvoice(price).status).toBe("completed");
    expect(failed(price)).toEqual(["line_amounts:warning"]);

    // A missing VAT counts as 0, so the total no longer adds up.
    expect(failed({ ...invoice, tax: "" })).toEqual(["totals_add:error"]);
    expect(failed({ ...invoice, dueDate: "2026-09-01" })).toEqual(["due_after_issue:error"]);

    const missing = checkInvoice({ ...invoice, invoiceNumber: " ", total: "" });
    expect(missing.status).toBe("needs_review");
    expect(missing.missing).toEqual(["invoice number", "total"]);
    expect(missing.checks.find((check) => check.rule === "totals_add")?.skipped).toBe(true);

    expect(failed({ ...invoice, subtotal: "abc", invoiceDate: "2026-02-30" })).toEqual([
      "format:error",
      "format:error",
      "totals_add:error",
    ]);
  });
});

describe("the public front page", () => {
  it("shows signed-out visitors the landing page with sign-in and sign-up", async () => {
    mockApi(anonymous);
    const { router } = await renderRoute("/");
    expect(
      await screen.findByRole("heading", { level: 1, name: /Stop retyping invoices/ }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/");
    const header = screen.getByRole("banner");
    expect(within(header).getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
    expect(within(header).getByRole("link", { name: "Create account" })).toHaveAttribute(
      "href",
      "/register",
    );
    expect(screen.getByRole("link", { name: "I already have an account" })).toHaveAttribute(
      "href",
      "/login",
    );
  });

  it("offers the free plan when billing is on", async () => {
    mockApi({
      ...anonymous,
      "GET /api/internal/meta": { ...meta, billing: { enabled: true, provider: "fake" } },
    });
    await renderRoute("/");
    const header = screen.getByRole("banner");
    expect(await within(header).findByRole("link", { name: "Start free" })).toHaveAttribute(
      "href",
      "/register",
    );
  });

  it("re-runs the checks as the visitor edits the example invoice", async () => {
    mockApi(anonymous);
    await renderRoute("/");
    expect(await screen.findByText("Goes straight through")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Smudged 8 read as 3" }));
    expect(screen.getByText("Held for a person")).toBeInTheDocument();
    expect(screen.getByLabelText("Line 2 amount")).toHaveValue("123.00");

    await userEvent.clear(screen.getByLabelText("Line 2 amount"));
    await userEvent.type(screen.getByLabelText("Line 2 amount"), "128.00");
    expect(screen.getByText("Goes straight through")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clean read" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("adds a field to the template's output and its check", async () => {
    mockApi(anonymous);
    await renderRoute("/");
    const field = await screen.findByRole("button", { name: /payment_terms_days/ });
    expect(screen.queryByText("Payment terms between 0 and 120 days")).not.toBeInTheDocument();
    await userEvent.click(field);
    expect(field).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Payment terms between 0 and 120 days")).toBeInTheDocument();
  });

  it("switches the use case", async () => {
    mockApi(anonymous);
    await renderRoute("/");
    await userEvent.click(await screen.findByRole("button", { name: /Expense claims/ }));
    expect(screen.getByText("Ready-made receipt template")).toBeInTheDocument();
  });
});

describe("the sign-up steps", () => {
  it("marks where a new user is", async () => {
    mockApi({ ...anonymous, "POST /api/internal/auth/register": { status: "ok" } });
    await renderRoute("/register");
    const steps = await screen.findByRole("list", { name: "Getting started" });
    expect(within(steps).getByText("Account").closest("li")).toHaveAttribute(
      "aria-current",
      "step",
    );
    await userEvent.type(screen.getByLabelText("Your name"), "Ada");
    await userEvent.type(screen.getByLabelText("Work email"), "ada@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "a long enough password");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByText("Check your email");
    expect(
      within(screen.getByRole("list", { name: "Getting started" }))
        .getByText("Confirm email")
        .closest("li"),
    ).toHaveAttribute("aria-current", "step");
  });
});
