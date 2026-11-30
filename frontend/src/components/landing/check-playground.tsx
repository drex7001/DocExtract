import { useMemo, useState } from "react";

import { StatusBadge } from "@/components/status-badge";
import { checkInvoice, type InvoiceCheck, type InvoiceInput } from "@/lib/invoice-checks";
import { cn } from "@/lib/utils";

import { CheckRow, SectionHead } from "./parts";

const CLEAN: InvoiceInput = {
  invoiceNumber: "HOS-2291",
  invoiceDate: "2026-09-14",
  dueDate: "2026-10-14",
  lines: [
    { description: "A4 paper 80 gsm, box", quantity: "10", unitPrice: "12.50", amount: "125.00" },
    { description: "Toner cartridge TN-421", quantity: "2", unitPrice: "64.00", amount: "128.00" },
    { description: "LED desk lamp", quantity: "3", unitPrice: "38.00", amount: "114.00" },
    { description: "Delivery", quantity: "", unitPrice: "", amount: "15.00" },
  ],
  subtotal: "382.00",
  discount: "0.00",
  tax: "80.22",
  total: "462.22",
};

function withLine(index: number, change: Partial<InvoiceInput["lines"][number]>): InvoiceInput {
  return {
    ...CLEAN,
    lines: CLEAN.lines.map((line, i) => (i === index ? { ...line, ...change } : line)),
  };
}

const PRESETS: { key: string; label: string; input: InvoiceInput }[] = [
  { key: "clean", label: "Clean read", input: CLEAN },
  { key: "smudge", label: "Smudged 8 read as 3", input: withLine(1, { amount: "123.00" }) },
  { key: "vat", label: "Missed the VAT line", input: { ...CLEAN, tax: "" } },
  { key: "total", label: "Total taken from the subtotal", input: { ...CLEAN, total: "382.00" } },
  { key: "due", label: "Order date read as due date", input: { ...CLEAN, dueDate: "2026-09-02" } },
  { key: "price", label: "Unit price misread", input: withLine(1, { unitPrice: "46.00" }) },
];

const RULE_LABELS: Record<InvoiceCheck["rule"], string> = {
  lines_sum: "Lines add up to the subtotal",
  totals_add: "Subtotal − discount + VAT = total",
  line_amounts: "Quantity × price on each line",
  due_after_issue: "Due date after invoice date",
  format: "Values can be read",
};

const FIELD_LABELS: Record<string, string> = {
  invoiceNumber: "Invoice number",
  invoiceDate: "Invoice date",
  dueDate: "Due date",
  subtotal: "Subtotal",
  discount: "Discount",
  tax: "VAT",
  total: "Total",
};

function fieldLabel(key: string): string {
  const line = /^lines\.(\d+)\.(\w+)$/.exec(key);
  if (line) {
    const part = { quantity: "quantity", unitPrice: "unit price", amount: "amount" }[line[2] ?? ""];
    return `Line ${Number(line[1]) + 1} ${part ?? ""}`;
  }
  return FIELD_LABELS[key] ?? key;
}

export function CheckPlayground() {
  const [input, setInput] = useState<InvoiceInput>(CLEAN);
  const [preset, setPreset] = useState<string | null>("clean");
  const result = useMemo(() => checkInvoice(input), [input]);

  function edit(change: (current: InvoiceInput) => InvoiceInput) {
    setInput(change);
    setPreset(null);
  }

  const errors = result.checks.filter((check) => !check.passed && check.severity === "error");
  const warnings = result.checks.filter((check) => !check.passed && check.severity === "warning");
  const held = result.status === "needs_review";

  let headline: string;
  let explanation: string;
  if (!held && warnings.length === 0) {
    headline = "Goes straight through";
    explanation = "Every check passed. Your system gets this invoice and nobody has to look at it.";
  } else if (!held) {
    headline = "Goes through, with a note";
    explanation =
      "Line arithmetic is only a warning in this template, so the invoice still goes through. The note travels with it for anyone who wants to look.";
  } else if (errors[0]) {
    headline = "Held for a person";
    explanation = `${errors[0].detail ?? RULE_LABELS[errors[0].rule]} A reviewer sees this field highlighted next to the page.`;
  } else {
    headline = "Held for a person";
    explanation = `Missing: ${result.missing.join(", ")}. A reviewer fills it in from the page.`;
  }

  function cell(key: string, value: string, onChange: (value: string) => void, align = "right") {
    const mark = result.marks[key];
    return (
      <input
        id={`try-${key}`}
        aria-label={fieldLabel(key)}
        inputMode={align === "right" ? "decimal" : undefined}
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
        className={cn(
          "w-full min-w-0 rounded-md border border-neutral-300 bg-neutral-50 px-2 py-1.5 font-mono text-sm text-neutral-900 tabular-nums focus:bg-white focus:outline-2 focus:outline-neutral-900",
          align === "right" ? "text-right" : "text-left",
          mark === "error" && "border-red-500 bg-red-50",
          mark === "warning" && "border-amber-500 bg-amber-50",
        )}
      />
    );
  }

  return (
    <section id="try" className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 md:pb-32">
      <SectionHead eyebrow="Try it" title="Try to slip a wrong number past it">
        The same invoice, with the same four checks DocExtract runs on every invoice. Change any
        value, or pick a mistake that really happens.
      </SectionHead>

      <div className="mb-5 flex flex-wrap gap-2" role="group" aria-label="Example mistakes">
        {PRESETS.map((item) => (
          <button
            key={item.key}
            type="button"
            aria-pressed={preset === item.key}
            onClick={() => {
              setInput(item.input);
              setPreset(item.key);
            }}
            className={cn(
              "rounded-full border px-3.5 py-2 text-sm transition-colors",
              preset === item.key
                ? "border-foreground bg-foreground text-background"
                : "bg-background hover:bg-accent",
            )}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)] lg:gap-10">
        <form
          aria-label="Example invoice"
          autoComplete="off"
          onSubmit={(event) => {
            event.preventDefault();
          }}
          className="grid min-w-0 gap-4 rounded-md p-5 shadow-xl sm:p-7"
          style={{ background: "var(--paper)", color: "var(--paper-ink)" }}
        >
          <div className="flex items-start justify-between gap-3">
            <div>
              <b className="block text-base font-bold">Halden Office Supply B.V.</b>
              <small className="text-xs text-neutral-500">Wijnhaven 61, 3011 WJ Rotterdam</small>
            </div>
            <span className="text-xl font-bold tracking-[0.12em]">INVOICE</span>
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            {(
              [
                ["invoiceNumber", "Invoice number"],
                ["invoiceDate", "Invoice date"],
                ["dueDate", "Due date"],
              ] as const
            ).map(([key, label]) => (
              <label
                key={key}
                className="grid min-w-0 gap-1 text-[11px] font-semibold tracking-wide text-neutral-500 uppercase"
              >
                {label}
                {cell(
                  key,
                  input[key],
                  (value) => {
                    edit((current) => ({ ...current, [key]: value }));
                  },
                  "left",
                )}
              </label>
            ))}
          </div>
          <div className="-mx-1 overflow-x-auto px-1">
            <table className="w-full min-w-[460px] border-collapse text-sm">
              <thead>
                <tr className="border-b-[1.5px] border-neutral-900 text-[10.5px] tracking-wide text-neutral-500 uppercase">
                  <th className="pb-1.5 text-left font-semibold">Line</th>
                  <th className="pb-1.5 pl-2 text-right font-semibold">Qty</th>
                  <th className="pb-1.5 pl-2 text-right font-semibold">Unit price</th>
                  <th className="pb-1.5 pl-2 text-right font-semibold">Amount</th>
                </tr>
              </thead>
              <tbody>
                {input.lines.map((line, index) => (
                  <tr key={line.description} className="border-b border-neutral-200">
                    <td className="py-1.5">{line.description}</td>
                    {(["quantity", "unitPrice", "amount"] as const).map((part) => (
                      <td
                        key={part}
                        className={cn(
                          "py-1.5 pl-2",
                          part === "quantity" ? "w-[72px]" : "w-[112px]",
                        )}
                      >
                        {cell(`lines.${index}.${part}`, line[part], (value) => {
                          edit((current) => ({
                            ...current,
                            lines: current.lines.map((l, i) =>
                              i === index ? { ...l, [part]: value } : l,
                            ),
                          }));
                        })}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="ml-auto grid w-full max-w-[300px] grid-cols-[1fr_130px] items-center gap-x-3 gap-y-2 text-sm">
            {(
              [
                ["subtotal", "Subtotal"],
                ["discount", "Discount"],
                ["tax", "VAT 21%"],
                ["total", "Total EUR"],
              ] as const
            ).map(([key, label]) => (
              <label key={key} className="contents">
                <span className={cn(key === "total" && "font-bold")}>{label}</span>
                {cell(key, input[key], (value) => {
                  edit((current) => ({ ...current, [key]: value }));
                })}
              </label>
            ))}
          </div>
        </form>

        <div className="grid min-w-0 gap-4 lg:sticky lg:top-20" aria-live="polite">
          <div
            className={cn(
              "grid gap-2 rounded-2xl border-[1.5px] p-5 transition-colors",
              held
                ? "border-amber-500 bg-amber-50 dark:bg-amber-950/30"
                : "border-emerald-600 bg-emerald-50 dark:bg-emerald-950/30",
            )}
          >
            <div className="flex flex-wrap items-center gap-2.5">
              <StatusBadge status={result.status} />
              <strong className="text-xl font-semibold tracking-tight">{headline}</strong>
            </div>
            <p className="text-[15px] leading-relaxed text-muted-foreground">{explanation}</p>
          </div>
          <div className="grid gap-2">
            {result.missing.length > 0 && (
              <CheckRow tone="error" label="Required fields are filled in">
                Missing: {result.missing.join(", ")}.
              </CheckRow>
            )}
            {result.checks.map((check, index) => (
              <CheckRow
                key={`${check.rule}-${String(index)}`}
                tone={check.passed ? "ok" : check.severity === "warning" ? "warning" : "error"}
                label={
                  check.rule === "format" && check.field
                    ? `${fieldLabel(check.field)} ${check.detail ?? ""}`
                    : RULE_LABELS[check.rule]
                }
              >
                {check.skipped
                  ? "Skipped: a value it needs is empty."
                  : check.rule === "format"
                    ? undefined
                    : check.detail}
              </CheckRow>
            ))}
          </div>
          <p className="border-l-2 border-foreground py-1 pl-3.5 text-sm leading-relaxed text-muted-foreground">
            Ordinary computer arithmetic gets{" "}
            <code className="font-mono text-foreground">0.1 + 0.2</code> wrong: it says{" "}
            <code className="font-mono text-foreground">{String(0.1 + 0.2)}</code>. DocExtract keeps
            every amount as an exact decimal, so the cents always match the paper.
          </p>
        </div>
      </div>
    </section>
  );
}
