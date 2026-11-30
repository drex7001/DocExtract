import {
  type CSSProperties,
  type ReactNode,
  type RefObject,
  useEffect,
  useRef,
  useState,
} from "react";

import { StatusBadge } from "@/components/status-badge";
import { prefersReducedMotion } from "@/lib/motion";
import { cn } from "@/lib/utils";

import { CheckRow, SectionHead } from "./parts";

const STOPS = ["Arrive", "Read", "Check", "Review", "Deliver"] as const;
const CANVAS_WIDTH = 760;

const STEPS = [
  {
    title: "It shows up however it shows up",
    body: [
      "A phone photo from a site visit, a scanned PDF, a file a supplier emailed. Drop it into DocExtract, or let your own software send it in.",
      "Before anything reads it, the photo is opened, turned the right way up and its pages are counted.",
    ],
    facts: ["PDF, JPG, PNG, WEBP, HEIC", "up to 20 MB", "up to 10 pages"],
  },
  {
    title: "It is read into the fields you asked for",
    body: [
      "The invoice template asks for the number, the dates, the supplier, every line and the totals. The answer always comes back in exactly those fields. Anything not printed on the page is left empty, never guessed. Dates are tidied up too: 14-09-2026 becomes 2026-09-14.",
      "Because of the coffee mark, the toner line is read as 123.00. The paper says 128.00.",
    ],
  },
  {
    title: "Then the numbers have to agree with each other",
    body: [
      "The lines must add up to the subtotal. Subtotal plus VAT must equal the total. Quantity times price must equal each line. One misread digit breaks two of these, so this invoice is held back for a person.",
      "Most invoices pass every check and go straight to the last stop.",
    ],
  },
  {
    title: "A person fixes the one field that's wrong",
    body: [
      "Your reviewer opens the queue and lands on the field that failed, right next to the page. One key to edit, one to approve, and the checks run again on the corrected value.",
      "Every correction is counted, so you can see which fields your documents get wrong most often.",
    ],
  },
  {
    title: "Then it goes where it's needed",
    body: [
      "Your accounting system is told the invoice is ready and picks it up. You can also download a batch as Excel or CSV. Amounts arrive exactly as printed, to the cent.",
    ],
  },
];

export function Journey() {
  const [active, setActive] = useState(0);
  const [scale, setScale] = useState(1);
  const [paths, setPaths] = useState<string[]>([]);
  const frameRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const stepRefs = useRef<(HTMLLIElement | null)[]>([]);

  // Scale the fixed-size canvas to its frame.
  useEffect(() => {
    const frame = frameRef.current;
    if (!frame) {
      return;
    }
    const update = () => {
      setScale(Math.min(1, frame.clientWidth / CANVAS_WIDTH) || 1);
    };
    const observer = new ResizeObserver(update);
    observer.observe(frame);
    const first = requestAnimationFrame(update);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(first);
    };
  }, []);

  // The step whose top has passed the reading line is the active stop.
  useEffect(() => {
    let pending = 0;
    const update = () => {
      pending = 0;
      const narrow = window.innerWidth < 1024;
      const line = narrow
        ? (stageRef.current?.getBoundingClientRect().bottom ?? 0) + 60
        : window.innerHeight * 0.52;
      let current = 0;
      stepRefs.current.forEach((step, index) => {
        if (step && step.getBoundingClientRect().top < line) {
          current = index;
        }
      });
      setActive(current);
    };
    const schedule = () => {
      pending ||= requestAnimationFrame(update);
    };
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    schedule();
    return () => {
      window.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      cancelAnimationFrame(pending);
    };
  }, []);

  // Connect the highlighted fields on the page to their keys once the page has turned upright.
  useEffect(() => {
    if (active !== 1) {
      return;
    }
    const timer = window.setTimeout(
      () => {
        setPaths(measureLinks(canvasRef.current, scale));
      },
      prefersReducedMotion() ? 20 : 820,
    );
    return () => {
      window.clearTimeout(timer);
    };
  }, [active, scale]);

  function goTo(index: number) {
    const step = stepRefs.current[index];
    if (!step) {
      return;
    }
    const narrow = window.innerWidth < 1024;
    const offset = narrow
      ? (stageRef.current?.getBoundingClientRect().height ?? 0) + 70
      : window.innerHeight * 0.3;
    window.scrollTo({
      top: step.getBoundingClientRect().top + window.scrollY - offset,
      behavior: prefersReducedMotion() ? "auto" : "smooth",
    });
    setActive(index);
  }

  return (
    <section id="journey" className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 md:pb-32">
      <SectionHead
        eyebrow="How it works"
        title="Follow one invoice from a phone photo to your books"
      >
        A supplier invoice, photographed sideways on a desk, with a coffee mark over one digit.
        Scroll to send it through.
      </SectionHead>

      <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,0.82fr)_minmax(0,1.18fr)] lg:gap-14">
        <ol className="grid">
          {STEPS.map((step, index) => (
            <li
              key={step.title}
              ref={(el) => {
                stepRefs.current[index] = el;
              }}
              className={cn(
                "grid content-center gap-3.5 py-6 transition-opacity duration-300",
                // Enough scrolling per stop for the sticky stage, capped so tall screens don't open gaps.
                index === 0
                  ? "min-h-[min(40vh,320px)] lg:min-h-[min(50vh,380px)]"
                  : "min-h-[min(62vh,480px)] lg:min-h-[min(65vh,480px)]",
                active === index ? "opacity-100" : "opacity-45",
              )}
            >
              <span className="text-xs font-medium tracking-wider text-muted-foreground uppercase">
                Stop {index + 1} · {STOPS[index]}
              </span>
              <h3 className="text-2xl font-semibold tracking-tight md:text-3xl">{step.title}</h3>
              {step.body.map((text) => (
                <p key={text} className="max-w-md leading-relaxed text-muted-foreground">
                  {text}
                </p>
              ))}
              {step.facts && (
                <div className="flex flex-wrap gap-2">
                  {step.facts.map((fact) => (
                    <span
                      key={fact}
                      className="rounded-full border bg-muted/50 px-2.5 py-1 text-xs text-muted-foreground"
                    >
                      {fact}
                    </span>
                  ))}
                </div>
              )}
            </li>
          ))}
        </ol>

        <div
          ref={stageRef}
          className="sticky top-14 z-10 -order-1 -mx-4 grid gap-3.5 bg-background px-4 py-3 sm:-mx-6 sm:px-6 lg:top-24 lg:order-none lg:mx-0 lg:bg-transparent lg:p-0"
        >
          <ol className="grid grid-cols-5 gap-1.5" aria-label="Stops">
            {STOPS.map((stop, index) => (
              <li key={stop}>
                <button
                  type="button"
                  aria-current={active === index ? "step" : undefined}
                  onClick={() => {
                    goTo(index);
                  }}
                  className={cn(
                    "grid w-full gap-2 pb-0.5 text-left text-[11px] font-medium sm:text-xs",
                    active === index ? "text-foreground" : "text-muted-foreground",
                  )}
                >
                  <span
                    className={cn(
                      "h-1 rounded-full transition-colors",
                      index === active
                        ? "bg-foreground"
                        : index < active
                          ? "bg-muted-foreground/50"
                          : "bg-border",
                    )}
                  />
                  {stop}
                </button>
              </li>
            ))}
          </ol>
          <div
            ref={frameRef}
            className="lp-frame rounded-2xl border bg-card shadow-lg"
            style={{ "--s": scale } as CSSProperties}
          >
            <Stage canvasRef={canvasRef} active={active} paths={active === 1 ? paths : []} />
          </div>
        </div>
      </div>
    </section>
  );
}

function measureLinks(canvas: HTMLDivElement | null, scale: number): string[] {
  if (!canvas) {
    return [];
  }
  const base = canvas.getBoundingClientRect();
  const paths: string[] = [];
  canvas.querySelectorAll<HTMLElement>("[data-j]").forEach((key) => {
    const field = canvas.querySelector<HTMLElement>(`.lp-doc [data-k="${key.dataset.j ?? ""}"]`);
    if (!field) {
      return;
    }
    const a = field.getBoundingClientRect();
    const b = key.getBoundingClientRect();
    if (a.width === 0 || b.width === 0) {
      return;
    }
    const x1 = (a.right - base.left) / scale + 3;
    const y1 = (a.top + a.height / 2 - base.top) / scale;
    const x2 = (b.left - base.left) / scale - 4;
    const y2 = (b.top + b.height / 2 - base.top) / scale;
    const mid = (x1 + x2) / 2;
    paths.push(
      `M${x1.toFixed(1)} ${y1.toFixed(1)} C ${mid.toFixed(1)} ${y1.toFixed(1)}, ${mid.toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`,
    );
  });
  return paths;
}

function Stage({
  canvasRef,
  active,
  paths,
}: {
  canvasRef: RefObject<HTMLDivElement | null>;
  active: number;
  paths: string[];
}) {
  return (
    <div ref={canvasRef} className="lp-canvas" data-state={active}>
      <article className="lp-doc" aria-label="Example invoice from Halden Office Supply">
        <div className="lp-photo" />
        <div className="flex items-start justify-between gap-3">
          <div>
            <b className="lp-f block text-[13px] leading-tight font-bold" data-k="vendor">
              Halden Office Supply B.V.
            </b>
            <small className="block text-[8.5px] leading-snug text-[var(--paper-muted)]">
              Wijnhaven 61, 3011 WJ Rotterdam
              <br />
              VAT NL853746291B01
            </small>
          </div>
          <div className="text-lg leading-none font-bold tracking-[0.12em]">INVOICE</div>
        </div>
        <dl className="mt-4 mb-3 grid grid-cols-[auto_1fr] gap-x-2.5 gap-y-0.5 text-[9.5px]">
          <dt className="text-[var(--paper-muted)]">Invoice no.</dt>
          <dd className="font-semibold">
            <span className="lp-f" data-k="number">
              HOS-2291
            </span>
          </dd>
          <dt className="text-[var(--paper-muted)]">Issued</dt>
          <dd className="font-semibold">
            <span className="lp-f" data-k="date">
              14-09-2026
            </span>
          </dd>
          <dt className="text-[var(--paper-muted)]">Due</dt>
          <dd className="font-semibold">
            <span className="lp-f" data-k="due">
              14-10-2026
            </span>
          </dd>
        </dl>
        <div className="mb-3 text-[9px] text-[var(--paper-muted)]">
          Bill to
          <br />
          <b className="text-[10px] text-[var(--paper-ink)]">Northwind Studio</b>
          <br />
          Keizersgracht 221, Amsterdam
        </div>
        <table>
          <thead>
            <tr>
              <th>Description</th>
              <th>Qty</th>
              <th>Unit</th>
              <th>Amount</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>A4 paper 80 gsm, box</td>
              <td>10</td>
              <td>12.50</td>
              <td>125.00</td>
            </tr>
            <tr>
              <td>Toner cartridge TN-421</td>
              <td>2</td>
              <td>64.00</td>
              <td>
                <span className="lp-f bad lp-smudge" data-k="l2">
                  128.00
                </span>
              </td>
            </tr>
            <tr>
              <td>LED desk lamp</td>
              <td>3</td>
              <td>38.00</td>
              <td>114.00</td>
            </tr>
            <tr>
              <td>Delivery</td>
              <td />
              <td />
              <td>15.00</td>
            </tr>
          </tbody>
        </table>
        <div className="mt-2.5 ml-auto grid w-[62%] grid-cols-[1fr_auto] gap-x-2.5 gap-y-[3px] text-[9.5px] tabular-nums">
          <span>Subtotal</span>
          <span className="lp-f" data-k="sub">
            382.00
          </span>
          <span>VAT 21%</span>
          <span>80.22</span>
          <span className="border-t-[1.5px] border-[var(--paper-ink)] pt-1 text-[11.5px] font-extrabold">
            Total due EUR
          </span>
          <span
            className="lp-f border-t-[1.5px] border-[var(--paper-ink)] pt-1 text-[11.5px] font-extrabold"
            data-k="total"
          >
            462.22
          </span>
        </div>
        <div className="absolute right-[22px] bottom-3.5 left-[22px] border-t border-[var(--paper-rule)] pt-1.5 text-[8px] text-[var(--paper-muted)]">
          Payment within 30 days to NL91 ABNA 0417 1643 00. Thank you for your order.
        </div>
      </article>
      <div className="lp-stamp" aria-hidden="true">
        APPROVED
      </div>

      <svg className="lp-links" width="760" height="540" aria-hidden="true">
        {paths.map((d) => (
          <path key={d} d={d} />
        ))}
      </svg>

      <div className="lp-panel">
        <Face index={0} active={active} label="Received">
          <div className="grid gap-1 rounded-xl border bg-muted/40 p-3.5 text-sm">
            <b className="font-mono text-[13px]">IMG_4471.HEIC</b>
            <span className="text-xs text-muted-foreground">
              Phone photo · 3.1 MB · uploaded by the site manager
            </span>
          </div>
          <div className="grid gap-2">
            <CheckRow tone="ok" label="Photo opened">
              Photos are read as images, PDFs page by page.
            </CheckRow>
            <CheckRow tone="ok" label="Turned the right way up">
              The page was sideways, so it was rotated before reading.
            </CheckRow>
            <CheckRow tone="ok" label="1 page counted">
              Pages are counted up front, and given back if reading fails.
            </CheckRow>
          </div>
        </Face>

        <Face index={1} active={active} label="Read into the invoice template's fields">
          <div className="lp-code">
            {"{\n  "}
            <span className="lp-k" data-j="number">
              {'"invoice_number"'}
            </span>
            {": "}
            <span className="lp-s">{'"HOS-2291"'}</span>
            {",\n  "}
            <span className="lp-k" data-j="date">
              {'"invoice_date"'}
            </span>
            {": "}
            <span className="lp-s">{'"2026-09-14"'}</span>
            {",\n  "}
            <span className="lp-k" data-j="due">
              {'"due_date"'}
            </span>
            {": "}
            <span className="lp-s">{'"2026-10-14"'}</span>
            {",\n  "}
            <span className="lp-k">{'"currency"'}</span>
            {": "}
            <span className="lp-s">{'"EUR"'}</span>
            {",\n  "}
            <span className="lp-k" data-j="vendor">
              {'"vendor"'}
            </span>
            {": { "}
            <span className="lp-k">{'"name"'}</span>
            {": "}
            <span className="lp-s">{'"Halden Office…"'}</span>
            {" },\n  "}
            <span className="lp-k">{'"line_items"'}</span>
            {": [\n    { "}
            <span className="lp-s">{'"A4 paper 80 gsm, box"'}</span>
            {", "}
            <span className="lp-k">{'"amount"'}</span>
            {": "}
            <span className="lp-n">125.00</span>
            {" },\n    { "}
            <span className="lp-s">{'"Toner cartridge TN-421"'}</span>
            {",\n      "}
            <span className="lp-k">{'"quantity"'}</span>
            {": "}
            <span className="lp-n">2</span>
            {", "}
            <span className="lp-k">{'"unit_price"'}</span>
            {": "}
            <span className="lp-n">64.00</span>
            {",\n      "}
            <span className="lp-k" data-j="l2">
              {'"amount"'}
            </span>
            {": "}
            <span className="lp-x">123.00</span>
            {" },\n    "}
            <span className="lp-d">… 2 more lines</span>
            {"\n  ],\n  "}
            <span className="lp-k" data-j="sub">
              {'"subtotal"'}
            </span>
            {": "}
            <span className="lp-n">382.00</span>
            {",\n  "}
            <span className="lp-k">{'"tax_total"'}</span>
            {": "}
            <span className="lp-n">80.22</span>
            {",\n  "}
            <span className="lp-k" data-j="total">
              {'"total"'}
            </span>
            {": "}
            <span className="lp-n">462.22</span>
            {"\n}"}
          </div>
        </Face>

        <Face index={2} active={active} label="Checked">
          <div className="grid gap-2">
            <CheckRow tone="error" label="Lines add up to the subtotal">
              The lines come to 377.00, the subtotal says 382.00.
            </CheckRow>
            <CheckRow tone="warning" label="Quantity × price on each line">
              Line 2: 2 × 64.00 is 128.00, but 123.00 was read.
            </CheckRow>
            <CheckRow tone="ok" label="Subtotal + VAT = total">
              382.00 + 80.22 = 462.22
            </CheckRow>
            <CheckRow tone="ok" label="Due date after invoice date">
              14 Oct 2026 is after 14 Sep 2026
            </CheckRow>
          </div>
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <StatusBadge status="needs_review" /> a check failed, so a person looks first
          </div>
        </Face>

        <Face index={3} active={active} label="Review queue · 1 of 3 waiting">
          <div className="grid gap-2.5 rounded-xl border bg-muted/40 p-3.5 text-sm">
            <span className="text-xs font-medium text-muted-foreground">Line 2 · amount</span>
            <div className="flex items-center gap-2.5 font-mono text-[15px] font-semibold tabular-nums">
              <s className="text-red-600 decoration-2 dark:text-red-400">123.00</s>
              <span aria-hidden="true">→</span>
              <b className="rounded-md border-[1.5px] border-emerald-600 px-2 py-1 text-emerald-700 dark:border-emerald-400 dark:text-emerald-300">
                128.00
              </b>
            </div>
            <div className="flex flex-wrap gap-x-3.5 gap-y-1.5 text-xs text-muted-foreground">
              <span>
                <Key>E</Key> edit
              </span>
              <span>
                <Key>A</Key> approve
              </span>
              <span>
                <Key>J</Key>
                <Key>K</Key> next / previous
              </span>
            </div>
          </div>
          <div className="grid gap-2">
            <CheckRow tone="ok" label="Lines add up to the subtotal">
              125.00 + 128.00 + 114.00 + 15.00 = 382.00
            </CheckRow>
            <CheckRow tone="ok" label="Quantity × price on each line">
              2 × 64.00 = 128.00
            </CheckRow>
          </div>
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <StatusBadge status="approved" /> 1 field corrected
          </div>
        </Face>

        <Face index={4} active={active} label="Delivered">
          <div className="overflow-hidden rounded-xl border text-xs">
            <div className="grid grid-cols-[1fr_auto] gap-2 border-b bg-muted/60 px-3 py-2 font-medium text-muted-foreground">
              <span>Accounts payable · new bills</span>
              <span>Amount</span>
            </div>
            <div className="grid grid-cols-[1fr_auto] items-center gap-2 px-3 py-2.5">
              <span className="grid">
                <b className="font-semibold">Halden Office Supply B.V.</b>
                <span className="text-muted-foreground">HOS-2291 · due 14 Oct 2026</span>
              </span>
              <b className="font-mono tabular-nums">EUR 462.22</b>
            </div>
          </div>
          <div className="grid gap-2">
            <Outlet name="Your system">
              Is told the invoice is ready and picks it up on its own.
            </Outlet>
            <Outlet name="Excel / CSV">Download a month of invoices as one sheet.</Outlet>
            <Outlet name="Exact">462.22 stays 462.22. Amounts are never rounded on the way.</Outlet>
          </div>
        </Face>
      </div>
    </div>
  );
}

function Face({
  index,
  active,
  label,
  children,
}: {
  index: number;
  active: number;
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="lp-face" data-on={index === active} aria-hidden={index !== active}>
      <p className="text-[11px] font-medium tracking-wider text-muted-foreground uppercase">
        {label}
      </p>
      {children}
    </div>
  );
}

function Outlet({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[88px_minmax(0,1fr)] items-center gap-2.5 rounded-lg border bg-muted/40 px-3 py-2.5 text-xs">
      <b className="font-semibold">{name}</b>
      <span className="text-muted-foreground">{children}</span>
    </div>
  );
}

function Key({ children }: { children: ReactNode }) {
  return (
    <kbd className="mr-1 rounded border border-b-2 bg-background px-1.5 py-0.5 font-mono text-[11px] font-semibold text-foreground">
      {children}
    </kbd>
  );
}
