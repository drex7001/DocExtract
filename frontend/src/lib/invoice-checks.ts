/**
 * The built-in invoice template's four rules over exact decimals, for the landing page's playground.
 * Same tolerance (0.02), severities and null handling as the backend rules engine (D-027): a rule with a
 * missing input is skipped, missing `add_equals` operands count as 0, warnings don't hold a document.
 */

const SCALE = 10_000n; // values are kept as integers × 10^4
const TOLERANCE = 200n; // 0.02

export type Severity = "error" | "warning";

export interface InvoiceLine {
  description: string;
  quantity: string;
  unitPrice: string;
  amount: string;
}

export interface InvoiceInput {
  invoiceNumber: string;
  invoiceDate: string;
  dueDate: string;
  lines: InvoiceLine[];
  subtotal: string;
  discount: string;
  tax: string;
  total: string;
}

export interface InvoiceCheck {
  rule: "lines_sum" | "totals_add" | "line_amounts" | "due_after_issue" | "format";
  passed: boolean;
  skipped?: boolean;
  severity?: Severity;
  /** The input the check points at: `subtotal`, `lines.1.amount`, … */
  field?: string;
  /** Plain-language explanation of a failure. */
  detail?: string;
}

export interface InvoiceResult {
  status: "completed" | "needs_review";
  checks: InvoiceCheck[];
  /** Required inputs left empty, by label. */
  missing: string[];
  /** Input key → how it is marked in the form. */
  marks: Record<string, Severity>;
}

/** A decimal with up to four places as an integer × 10^4; null when empty, "invalid" otherwise. */
export function parseDecimal(raw: string): bigint | null | "invalid" {
  let text = raw.trim().replace(/,/g, "");
  if (text === "") {
    return null;
  }
  if (!/^-?\d+(\.\d{1,4})?$/.test(text)) {
    return "invalid";
  }
  const negative = text.startsWith("-");
  if (negative) {
    text = text.slice(1);
  }
  const [whole = "0", fraction = ""] = text.split(".");
  const value = BigInt(whole) * SCALE + BigInt((fraction + "0000").slice(0, 4));
  return negative ? -value : value;
}

/** At least two decimal places, more only when present: 382.00, 0.125. */
export function formatDecimal(value: bigint): string {
  const negative = value < 0n;
  const magnitude = negative ? -value : value;
  const fraction = (magnitude % SCALE).toString().padStart(4, "0");
  const shown = fraction.slice(0, 2) + fraction.slice(2).replace(/0+$/, "");
  return `${negative ? "-" : ""}${(magnitude / SCALE).toString()}.${shown}`;
}

function abs(value: bigint): bigint {
  return value < 0n ? -value : value;
}

function isDate(text: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    return false;
  }
  const parsed = new Date(`${text}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === text;
}

export function checkInvoice(input: InvoiceInput): InvoiceResult {
  const checks: InvoiceCheck[] = [];
  const missing: string[] = [];
  const marks: Record<string, Severity> = {};

  function number(key: string, raw: string): bigint | null {
    const value = parseDecimal(raw);
    if (value === "invalid") {
      checks.push({
        rule: "format",
        passed: false,
        severity: "error",
        field: key,
        detail: "isn't a number",
      });
      marks[key] = "error";
      return null;
    }
    return value;
  }

  const issued = input.invoiceDate.trim();
  const due = input.dueDate.trim();
  if (!input.invoiceNumber.trim()) {
    missing.push("invoice number");
    marks.invoiceNumber = "error";
  }
  if (!issued) {
    missing.push("invoice date");
    marks.invoiceDate = "error";
  } else if (!isDate(issued)) {
    checks.push({
      rule: "format",
      passed: false,
      severity: "error",
      field: "invoiceDate",
      detail: "isn't a date (YYYY-MM-DD)",
    });
    marks.invoiceDate = "error";
  }
  if (due && !isDate(due)) {
    checks.push({
      rule: "format",
      passed: false,
      severity: "error",
      field: "dueDate",
      detail: "isn't a date (YYYY-MM-DD)",
    });
    marks.dueDate = "error";
  }

  const lines = input.lines.map((line, index) => {
    const amountKey = `lines.${index}.amount`;
    const amount = number(amountKey, line.amount);
    if (amount === null && marks[amountKey] === undefined) {
      missing.push(`amount on line ${index + 1}`);
      marks[amountKey] = "error";
    }
    return {
      quantity: number(`lines.${index}.quantity`, line.quantity),
      unitPrice: number(`lines.${index}.unitPrice`, line.unitPrice),
      amount,
    };
  });
  const subtotal = number("subtotal", input.subtotal);
  const discount = number("discount", input.discount);
  const tax = number("tax", input.tax);
  const total = number("total", input.total);
  if (total === null && marks.total === undefined) {
    missing.push("total");
    marks.total = "error";
  }

  // lines_sum: the line amounts add up to the subtotal.
  if (subtotal === null) {
    checks.push({ rule: "lines_sum", passed: true, skipped: true });
  } else {
    const sum = lines.reduce((acc, line) => acc + (line.amount ?? 0n), 0n);
    if (abs(sum - subtotal) <= TOLERANCE) {
      checks.push({
        rule: "lines_sum",
        passed: true,
        detail: `The lines add up to ${formatDecimal(sum)}.`,
      });
    } else {
      checks.push({
        rule: "lines_sum",
        passed: false,
        severity: "error",
        field: "subtotal",
        detail: `The lines add up to ${formatDecimal(sum)}, but the subtotal says ${formatDecimal(subtotal)}.`,
      });
      marks.subtotal = "error";
    }
  }

  // totals_add: subtotal − discount + tax = total.
  if (total === null) {
    checks.push({ rule: "totals_add", passed: true, skipped: true });
  } else {
    const sum = (subtotal ?? 0n) - (discount ?? 0n) + (tax ?? 0n);
    const sentence = `${formatDecimal(subtotal ?? 0n)} − ${formatDecimal(discount ?? 0n)} + ${formatDecimal(tax ?? 0n)} = ${formatDecimal(sum)}`;
    if (abs(sum - total) <= TOLERANCE) {
      checks.push({ rule: "totals_add", passed: true, detail: `${sentence}.` });
    } else {
      checks.push({
        rule: "totals_add",
        passed: false,
        severity: "error",
        field: "total",
        detail: `${sentence}, but the total says ${formatDecimal(total)}.`,
      });
      marks.total = "error";
    }
  }

  // line_amounts: quantity × unit price = amount on each line (a warning).
  let linesAgree = true;
  for (const [index, line] of lines.entries()) {
    if (line.quantity === null || line.unitPrice === null || line.amount === null) {
      continue;
    }
    const product = (line.quantity * line.unitPrice) / SCALE;
    if (abs(product - line.amount) > TOLERANCE) {
      linesAgree = false;
      const key = `lines.${index}.amount`;
      checks.push({
        rule: "line_amounts",
        passed: false,
        severity: "warning",
        field: key,
        detail: `Line ${index + 1}: ${formatDecimal(line.quantity).replace(/\.00$/, "")} × ${formatDecimal(line.unitPrice)} = ${formatDecimal(product)}, but the amount says ${formatDecimal(line.amount)}.`,
      });
      marks[key] ??= "warning";
    }
  }
  if (linesAgree) {
    checks.push({ rule: "line_amounts", passed: true });
  }

  // due_after_issue: the due date is not before the invoice date.
  if (!issued || !due || !isDate(issued) || !isDate(due)) {
    checks.push({ rule: "due_after_issue", passed: true, skipped: true });
  } else if (due >= issued) {
    checks.push({ rule: "due_after_issue", passed: true });
  } else {
    checks.push({
      rule: "due_after_issue",
      passed: false,
      severity: "error",
      field: "dueDate",
      detail: `The due date ${due} is before the invoice date ${issued}.`,
    });
    marks.dueDate = "error";
  }

  const held =
    missing.length > 0 || checks.some((check) => !check.passed && check.severity === "error");
  return { status: held ? "needs_review" : "completed", checks, missing, marks };
}
