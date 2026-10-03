import { useState } from "react";

import { cn } from "@/lib/utils";

import { Eyebrow, SectionHead } from "./parts";

interface ShapeField {
  key: string;
  kind: string;
  value: string;
  custom: boolean;
  note?: string;
}

const FIELDS: ShapeField[] = [
  { key: "invoice_number", kind: "text", value: '"HOS-2291"', custom: false },
  { key: "invoice_date", kind: "date", value: '"2026-09-14"', custom: false },
  { key: "due_date", kind: "date", value: '"2026-10-14"', custom: false },
  { key: "currency", kind: "currency", value: '"EUR"', custom: false },
  { key: "vendor", kind: "group", value: '{ "name": "Halden Office Supply B.V." }', custom: false },
  {
    key: "buyer",
    kind: "group",
    value: '{ "name": "Northwind Studio", "tax_id": null }',
    custom: false,
    note: "no tax id printed",
  },
  { key: "line_items", kind: "list", value: "[ …4 lines ]", custom: false },
  { key: "subtotal", kind: "money", value: "382.00", custom: false },
  { key: "tax_total", kind: "money", value: "80.22", custom: false },
  { key: "total", kind: "money", value: "462.22", custom: false },
  { key: "iban", kind: "text", value: '"NL91ABNA0417164300"', custom: true },
  { key: "payment_terms_days", kind: "whole number", value: "30", custom: true },
  { key: "po_number", kind: "text", value: "null", custom: true, note: "not on this invoice" },
  { key: "cost_center", kind: "one of a list", value: '"office"', custom: true },
];

const START = new Set(
  FIELDS.filter((f) => f.key !== "buyer" && (!f.custom || f.key === "iban")).map((f) => f.key),
);

const RULES = [
  { label: "Lines add up to the subtotal", needs: ["line_items", "subtotal"] },
  { label: "Subtotal + VAT = total", needs: ["subtotal", "tax_total", "total"] },
  { label: "Quantity × price on each line", needs: ["line_items"] },
  { label: "Due date after invoice date", needs: ["invoice_date", "due_date"] },
  { label: "Currency is a real currency code", needs: ["currency"] },
  { label: "IBAN looks like an IBAN", needs: ["iban"] },
  { label: "Payment terms between 0 and 120 days", needs: ["payment_terms_days"] },
];

/** JSON-ish colouring for a field value: strings, numbers and null. */
function Value({ text }: { text: string }) {
  const parts = text.split(/("[^"]*"|-?\d+(?:\.\d+)?|null)/);
  return (
    <>
      {parts.map((part, index) => {
        if (part.startsWith('"')) {
          const isKey = parts[index + 1]?.trimStart().startsWith(":") ?? false;
          return (
            <span key={index} className={isKey ? "lp-k" : "lp-s"}>
              {part}
            </span>
          );
        }
        if (/^(-?\d|null)/.test(part)) {
          return (
            <span key={index} className="lp-n">
              {part}
            </span>
          );
        }
        return part;
      })}
    </>
  );
}

export function TemplateShaper() {
  const [on, setOn] = useState<Set<string>>(START);
  const [added, setAdded] = useState<string | null>(null);

  function toggle(key: string) {
    const next = new Set(on);
    if (next.has(key)) {
      next.delete(key);
      setAdded(null);
    } else {
      next.add(key);
      setAdded(key);
    }
    setOn(next);
  }

  const shown = FIELDS.filter((field) => on.has(field.key));
  const rules = RULES.filter((rule) => rule.needs.every((key) => on.has(key)));

  function chips(custom: boolean) {
    return (
      <div className="flex flex-wrap gap-2">
        {FIELDS.filter((field) => field.custom === custom).map((field) => (
          <button
            key={field.key}
            type="button"
            aria-pressed={on.has(field.key)}
            onClick={() => {
              toggle(field.key);
            }}
            className={cn(
              "inline-flex items-center gap-2 rounded-lg border-[1.5px] px-3 py-2 font-mono text-xs transition-colors",
              on.has(field.key)
                ? "border-foreground bg-accent text-foreground"
                : "border-dashed text-muted-foreground hover:text-foreground",
            )}
          >
            {field.key}
            <small className="font-sans text-[11px] opacity-70">{field.kind}</small>
          </button>
        ))}
      </div>
    );
  }

  return (
    <section id="shape" className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 md:pb-32">
      <SectionHead eyebrow="Templates" title="You decide which fields come out">
        A template is the list of fields you want from a kind of document, and the checks they must
        pass. Switch fields on and off and watch the result and its checks change.
      </SectionHead>

      <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)] lg:gap-10">
        <div className="grid gap-6">
          <div className="grid gap-2.5">
            <Eyebrow>From the ready-made invoice template</Eyebrow>
            {chips(false)}
          </div>
          <div className="grid gap-2.5">
            <Eyebrow>Fields your team adds</Eyebrow>
            {chips(true)}
          </div>
          <div className="grid gap-2.5 border-t pt-5 text-[15px] leading-relaxed text-muted-foreground">
            <p>
              Four templates are ready to use: invoice, credit note, receipt and purchase order.
              Build your own for any other document and try it on a real one before you switch it
              on.
            </p>
            <p>
              Not sure what someone uploaded? DocExtract can recognise the kind of document and pick
              the right template, so one inbox can take a mixed pile.
            </p>
          </div>
        </div>
        <div className="grid min-w-0 gap-4">
          <div className="lp-code min-h-[340px] overflow-x-auto text-xs" aria-live="polite">
            {shown.length === 0 ? (
              <span className="lp-d">{"{ }  switch a field on"}</span>
            ) : (
              <>
                {"{\n"}
                {shown.map((field, index) => (
                  <span key={field.key} className={field.key === added ? "lp-new" : undefined}>
                    {"  "}
                    <span className="lp-k">&quot;{field.key}&quot;</span>
                    {": "}
                    <Value text={field.value} />
                    {index < shown.length - 1 ? "," : ""}
                    {field.note && <span className="lp-note">{`  ← ${field.note}`}</span>}
                    {"\n"}
                  </span>
                ))}
                {"}"}
              </>
            )}
          </div>
          <div className="grid gap-2.5">
            <Eyebrow>Checks this template runs</Eyebrow>
            <div className="flex flex-wrap gap-2">
              {rules.length === 0 ? (
                <span className="text-sm text-muted-foreground">
                  None yet: switch on the fields they check.
                </span>
              ) : (
                rules.map((rule) => (
                  <span
                    key={rule.label}
                    className="rounded-md border bg-muted/50 px-2.5 py-1.5 text-xs"
                  >
                    {rule.label}
                  </span>
                ))
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
