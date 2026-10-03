import { ArrowDown, ArrowRight } from "lucide-react";
import { type ReactNode, useState } from "react";

import { cn } from "@/lib/utils";

import { SectionHead } from "./parts";

interface UseCase {
  team: string;
  summary: string;
  documents: string[];
  template: string;
  fields: string[];
  checks: string[];
  destination: string;
  outcome: string;
}

const CASES: UseCase[] = [
  {
    team: "Accounts payable",
    summary: "Supplier bills, every month, in every layout.",
    documents: ["Supplier invoices", "Credit notes"],
    template: "Ready-made invoice and credit note templates",
    fields: ["Supplier", "Invoice number", "Invoice and due date", "Every line", "VAT", "Total"],
    checks: [
      "Lines add up to the subtotal",
      "Subtotal + VAT = total",
      "Due date after invoice date",
    ],
    destination: "Your accounting system or ERP, or an Excel sheet for the month",
    outcome: "Invoices that add up are ready to post without anyone opening them.",
  },
  {
    team: "Expense claims",
    summary: "Receipts photographed on the go.",
    documents: ["Taxi and travel receipts", "Restaurant bills", "Shop receipts"],
    template: "Ready-made receipt template",
    fields: ["Merchant", "Date and time", "Currency", "Tax", "Tip", "Total", "Payment method"],
    checks: [
      "Items add up (flagged if not)",
      "Subtotal + tax + tip = total",
      "Card digits look right",
    ],
    destination: "Your expense tool, or a CSV for payroll",
    outcome: "Staff snap a photo; the receipt arrives already typed up, with anything odd flagged.",
  },
  {
    team: "Purchasing and sales orders",
    summary: "Orders arriving as PDFs instead of in your system.",
    documents: ["Purchase orders from customers", "Order confirmations from suppliers"],
    template: "Ready-made purchase order template",
    fields: ["PO number", "Buyer", "Items and quantities", "Prices", "Delivery date"],
    checks: [
      "Lines add up to the subtotal",
      "Subtotal + tax = total",
      "Delivery date after order date",
    ],
    destination: "Your order or stock system",
    outcome: "Orders are entered the minute they arrive, with no retyping.",
  },
  {
    team: "Bookkeeping firms",
    summary: "Shoeboxes of paperwork from many clients.",
    documents: ["Invoices", "Receipts", "Credit notes", "A mixed pile of all three"],
    template: "DocExtract recognises each document and picks the template",
    fields: ["Whatever each kind of document needs"],
    checks: ["The checks of each template"],
    destination: "Each client's own books or spreadsheet",
    outcome: "Keep every client in a separate workspace and switch between them in one click.",
  },
  {
    team: "Operations and logistics",
    summary: "The forms only your industry has.",
    documents: ["Delivery notes", "Bills of lading", "Utility bills", "Timesheets"],
    template: "Your own template, built in the browser",
    fields: [
      "Shipment number",
      "Weights",
      "Meter readings",
      "Hours",
      "Anything printed on the form",
    ],
    checks: ["Rules you set: ranges, formats, required fields, sums"],
    destination: "Your operations system or a shared sheet",
    outcome: "Any document with a fixed set of facts on it can be read this way.",
  },
  {
    team: "Software products",
    summary: "Your customers upload documents to your app.",
    documents: ["Whatever your users send you"],
    template: "Templates you control, one per kind of document",
    fields: ["Exactly the fields your app stores"],
    checks: ["Your rules, so bad data never reaches your database"],
    destination: "Your own application, as soon as each document is ready",
    outcome: "Add document reading to your product without building it yourself.",
  },
];

export function UseCases() {
  const [selected, setSelected] = useState(0);
  const current = CASES[selected];
  if (!current) {
    return null;
  }

  return (
    <section id="use-cases" className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 md:pb-32">
      <SectionHead eyebrow="Who it's for" title="Wherever someone retypes documents today">
        Pick a team to see what it sends in, what comes out, and where it goes.
      </SectionHead>

      <div className="grid items-start gap-6 lg:grid-cols-[260px_minmax(0,1fr)] lg:gap-10">
        <div
          role="group"
          aria-label="Teams"
          className="-mx-1 flex gap-1.5 overflow-x-auto px-1 pb-1 lg:mx-0 lg:grid lg:overflow-visible lg:p-0"
        >
          {CASES.map((item, index) => (
            <button
              key={item.team}
              type="button"
              aria-pressed={selected === index}
              onClick={() => {
                setSelected(index);
              }}
              className={cn(
                "grid shrink-0 gap-0.5 rounded-xl border px-4 py-3 text-left transition-colors",
                selected === index
                  ? "border-foreground bg-foreground text-background"
                  : "bg-background hover:bg-accent",
              )}
            >
              <span className="text-sm font-semibold whitespace-nowrap lg:whitespace-normal">
                {item.team}
              </span>
              <span
                className={cn(
                  "hidden text-xs lg:block",
                  selected === index ? "text-background/70" : "text-muted-foreground",
                )}
              >
                {item.summary}
              </span>
            </button>
          ))}
        </div>

        <div key={selected} className="lp-case-in grid min-w-0 gap-5">
          <div className="grid items-stretch gap-2 md:grid-cols-[repeat(4,minmax(0,1fr))] md:gap-0">
            <Stage title="Comes in">
              <ul className="grid gap-1.5">
                {current.documents.map((doc) => (
                  <li key={doc} className="flex items-center gap-2 text-sm">
                    <span
                      aria-hidden="true"
                      className="h-4 w-3 shrink-0 rounded-[2px] border border-muted-foreground/60 bg-background"
                    />
                    {doc}
                  </li>
                ))}
              </ul>
            </Stage>
            <Stage title="Read as">
              <div className="flex flex-wrap gap-1.5">
                {current.fields.map((field) => (
                  <span key={field} className="rounded-md border bg-background px-2 py-1 text-xs">
                    {field}
                  </span>
                ))}
              </div>
            </Stage>
            <Stage title="Checked">
              <ul className="grid gap-1.5">
                {current.checks.map((check) => (
                  <li key={check} className="flex gap-2 text-sm leading-snug">
                    <span aria-hidden="true" className="text-emerald-600 dark:text-emerald-400">
                      ✓
                    </span>
                    {check}
                  </li>
                ))}
              </ul>
            </Stage>
            <Stage title="Goes to" last>
              <p className="text-sm leading-snug">{current.destination}</p>
            </Stage>
          </div>
          <div className="grid gap-1.5 border-l-2 border-foreground pl-4">
            <p className="text-lg leading-snug font-semibold tracking-tight">{current.outcome}</p>
            <p className="text-sm text-muted-foreground">{current.template}</p>
          </div>
        </div>
      </div>
    </section>
  );
}

function Stage({
  title,
  last = false,
  children,
}: {
  title: string;
  last?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="relative grid min-w-0 content-start gap-3 rounded-xl border bg-muted/40 p-4 md:rounded-none md:border-l-0 md:first:rounded-l-xl md:first:border-l md:last:rounded-r-xl">
      <span className="text-[11px] font-medium tracking-wider text-muted-foreground uppercase">
        {title}
      </span>
      {children}
      {!last && (
        <>
          <span
            aria-hidden="true"
            className="absolute top-1/2 -right-3 z-10 hidden size-6 -translate-y-1/2 place-items-center rounded-full border bg-background md:grid"
          >
            <ArrowRight className="size-3.5" />
          </span>
          <span
            aria-hidden="true"
            className="absolute -bottom-[17px] left-1/2 z-10 grid size-6 -translate-x-1/2 place-items-center rounded-full border bg-background md:hidden"
          >
            <ArrowDown className="size-3.5" />
          </span>
        </>
      )}
    </div>
  );
}
