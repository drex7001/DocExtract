import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { prefersReducedMotion } from "@/lib/motion";
import { STATUS_LABELS } from "@/lib/status";
import { cn } from "@/lib/utils";

import { Eyebrow, SectionLink } from "./parts";

type FeedStatus = "completed" | "needs_review" | "approved";

interface FeedItem {
  status: FeedStatus;
  file: string;
  amount: string;
  note: string;
  shape: "page" | "receipt" | "wide" | "photo";
}

// Example documents only; the page says so above the list.
const FEED: FeedItem[] = [
  {
    status: "completed",
    file: "halden-2291.pdf",
    amount: "EUR 462.22",
    note: "Invoice · every check passed",
    shape: "page",
  },
  {
    status: "needs_review",
    file: "IMG_4471.HEIC",
    amount: "EUR 462.22",
    note: "Invoice · the lines are 5.00 short of the subtotal",
    shape: "photo",
  },
  {
    status: "completed",
    file: "taxi-0930.jpg",
    amount: "GBP 18.60",
    note: "Receipt · every check passed",
    shape: "receipt",
  },
  {
    status: "completed",
    file: "PO-7781.pdf",
    amount: "USD 12,480.00",
    note: "Purchase order · 2 pages",
    shape: "wide",
  },
  {
    status: "approved",
    file: "IMG_4471.HEIC",
    amount: "EUR 462.22",
    note: "Invoice · 1 field corrected by a reviewer",
    shape: "photo",
  },
  {
    status: "completed",
    file: "meridian-CN-0412.pdf",
    amount: "EUR -96.00",
    note: "Credit note · every check passed",
    shape: "page",
  },
  {
    status: "needs_review",
    file: "scan_0007.pdf",
    amount: "—",
    note: "Invoice · the invoice number is missing",
    shape: "page",
  },
  {
    status: "completed",
    file: "cloud-hosting-sept.pdf",
    amount: "USD 1,204.17",
    note: "Invoice · 3 pages · every check passed",
    shape: "page",
  },
  {
    status: "completed",
    file: "cafe-receipt.webp",
    amount: "EUR 7.40",
    note: "Receipt · every check passed",
    shape: "receipt",
  },
];

const VISIBLE = 6;
const DOT: Record<FeedStatus, string> = {
  completed: "bg-emerald-400",
  needs_review: "bg-amber-400",
  approved: "bg-indigo-400",
};

function feedItem(n: number): FeedItem {
  return FEED[n % FEED.length] ?? (FEED[0] as FeedItem);
}

/** A clock reading for the n-th example event, starting at 10:42:07. */
function feedTime(n: number): string {
  const seconds = 10 * 3600 + 42 * 60 + 7 + n * 6 + ((n * 7) % 5);
  return [seconds / 3600, (seconds / 60) % 60, seconds % 60]
    .map((part) => String(Math.floor(part)).padStart(2, "0"))
    .join(":");
}

export function Hero({ billing }: { billing: boolean }) {
  return (
    <section className="mx-auto grid w-full max-w-6xl items-center gap-12 px-4 pt-14 pb-20 sm:px-6 md:pt-20 lg:grid-cols-[1.05fr_1fr] lg:gap-16">
      <div className="grid min-w-0 gap-7">
        <Eyebrow>Invoices · receipts · credit notes · purchase orders</Eyebrow>
        <h1 className="text-[2.6rem] leading-[1.02] font-semibold tracking-tight text-balance sm:text-6xl lg:text-7xl">
          Stop retyping invoices.{" "}
          <span className="block text-muted-foreground">Stop rechecking them, too.</span>
        </h1>
        <p className="max-w-xl text-lg leading-relaxed text-muted-foreground md:text-xl">
          DocExtract reads your business documents, checks that the numbers on each one add up, and
          only asks a person to look at the ones that don&apos;t.
        </p>
        <div className="flex flex-wrap gap-3">
          <Button asChild size="lg">
            <Link to="/register">{billing ? "Start free" : "Create an account"}</Link>
          </Button>
          <Button asChild size="lg" variant="outline">
            <SectionLink to="try">Try to fool the checks</SectionLink>
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">
          PDFs, scans and phone photos · up to 10 pages each · open source
        </p>
      </div>
      <Feed />
    </section>
  );
}

function Feed() {
  const [count, setCount] = useState(VISIBLE);

  useEffect(() => {
    if (prefersReducedMotion()) {
      return;
    }
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        setCount((n) => n + 1);
      }
    }, 2400);
    return () => {
      window.clearInterval(timer);
    };
  }, []);

  const rows = Array.from({ length: VISIBLE }, (_, i) => count - 1 - i);
  const tray = Array.from({ length: 7 }, (_, i) => count + i);

  return (
    <div
      className="lp-console min-w-0 overflow-hidden rounded-2xl border shadow-xl"
      style={{ background: "var(--console)", color: "var(--console-fg)" }}
    >
      <div className="flex items-center justify-between gap-3 border-b border-white/10 px-5 py-3.5 font-mono text-[11px] text-neutral-400">
        <span>
          <b className="font-semibold text-neutral-200">Today&apos;s documents</b> · as they finish
        </span>
        <span>example</span>
      </div>
      <div aria-hidden="true" className="h-[92px] overflow-hidden px-5 pt-4">
        <div key={count} className="lp-tray flex items-end gap-2.5">
          {tray.map((n) => (
            <MiniDoc key={n} shape={feedItem(n).shape} />
          ))}
        </div>
      </div>
      <ol
        className="grid min-h-[330px] content-start gap-0.5 px-2.5 pt-1.5 pb-3.5"
        aria-label="Example documents"
      >
        {rows.map((n, i) => {
          const item = feedItem(n);
          return (
            <li
              key={n}
              className={cn(
                "grid grid-cols-[58px_minmax(0,1fr)_auto] gap-x-3 gap-y-0.5 rounded-lg px-2 py-2 font-mono text-xs leading-relaxed",
                i === 0 && "lp-ev-in bg-white/5",
              )}
            >
              <span className="text-neutral-500">{feedTime(n)}</span>
              <span className="truncate font-semibold">
                <span
                  aria-hidden="true"
                  className={cn(
                    "mr-2 inline-block size-[7px] rounded-full align-[1px]",
                    DOT[item.status],
                  )}
                />
                {STATUS_LABELS[item.status]} · {item.file}
              </span>
              <span className="text-right tabular-nums">{item.amount}</span>
              <span
                className={cn(
                  "col-span-2 col-start-2 truncate",
                  item.status === "needs_review" ? "text-amber-300" : "text-neutral-500",
                )}
              >
                {item.note}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

function MiniDoc({ shape }: { shape: FeedItem["shape"] }) {
  const size = {
    page: "h-[62px] w-[46px]",
    photo: "h-[62px] w-[46px] -rotate-[8deg]",
    receipt: "h-[74px] w-[30px]",
    wide: "h-[46px] w-[62px]",
  }[shape];
  return (
    <div className={cn("lp-mini", size)}>
      <i />
      <i />
      <i />
      <i style={{ width: "70%" }} />
    </div>
  );
}
