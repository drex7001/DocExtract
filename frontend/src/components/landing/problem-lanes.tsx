import type { CSSProperties } from "react";

import { SectionHead } from "./parts";

const LANES = [
  {
    name: "Typing it in by hand",
    body: "Someone opens each document and keys every line into the accounting system.",
    breaks: "Falls behind at month end",
    reach: "58%",
  },
  {
    name: "Layout templates",
    body: "Draw boxes on a supplier's layout once, then read the same spots on every invoice from them.",
    breaks: "New supplier, new template",
    reach: "36%",
  },
  {
    name: "Pasting into a chatbot",
    body: "Reads any layout, but answers in whatever shape it likes and sometimes writes a total that isn't on the page.",
    breaks: "You reread every answer",
    reach: "70%",
  },
];

export function ProblemLanes() {
  return (
    <section id="today" className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 md:pb-32">
      <SectionHead eyebrow="The problem" title="Every way into your books breaks somewhere">
        Suppliers send PDFs, scans and phone photos, each in its own layout. Someone has to get the
        numbers into your system. Here is how that usually goes.
      </SectionHead>

      <div className="grid gap-x-5 md:grid-cols-[minmax(0,1fr)_132px]">
        {LANES.map((lane) => (
          <div
            key={lane.name}
            className="grid items-center gap-3 border-t py-6 md:col-start-1 md:grid-cols-[minmax(180px,280px)_minmax(0,1fr)] md:gap-7"
          >
            <div className="grid gap-1.5">
              <b className="text-base font-semibold">{lane.name}</b>
              <p className="text-sm leading-relaxed text-muted-foreground">{lane.body}</p>
            </div>
            <div className="lp-track" style={{ "--reach": lane.reach } as CSSProperties}>
              <span className="lp-halt rounded-md border-2 border-red-600 bg-background px-2.5 py-1 text-[11px] leading-tight font-semibold tracking-wide text-red-700 uppercase dark:border-red-400 dark:text-red-300">
                {lane.breaks}
              </span>
            </div>
          </div>
        ))}
        <div className="grid items-center gap-3 border-y py-6 md:col-start-1 md:grid-cols-[minmax(180px,280px)_minmax(0,1fr)] md:gap-7">
          <div className="grid gap-1.5">
            <b className="text-base font-semibold">DocExtract</b>
            <p className="text-sm leading-relaxed text-muted-foreground">
              Reads any layout into the fields you choose, checks the arithmetic, and holds back
              only what fails.
            </p>
          </div>
          <div className="lp-track ours">
            <div className="absolute inset-0 flex items-center justify-around">
              {["read", "check", "ask a person if needed"].map((stop) => (
                <span
                  key={stop}
                  className="rounded-full border-[1.5px] border-foreground bg-background px-2 py-1 text-[11px] font-medium whitespace-nowrap sm:px-2.5"
                >
                  {stop}
                </span>
              ))}
            </div>
          </div>
        </div>
        <div className="mt-4 grid content-center justify-items-start gap-1.5 border-t-4 border-double border-muted-foreground pt-4 md:col-start-2 md:row-span-4 md:row-start-1 md:mt-0 md:border-t-0 md:border-l-4 md:pt-0 md:pl-4">
          <b className="text-lg font-semibold">Your books</b>
          <small className="text-sm leading-snug text-muted-foreground">
            ERP, accounting system, spreadsheet
          </small>
        </div>
      </div>
      <p className="mt-10 max-w-3xl text-xl leading-snug font-semibold tracking-tight text-balance md:text-2xl">
        Reading documents is mostly solved. The hard part is knowing{" "}
        <span className="underline decoration-2 underline-offset-4">
          which ones you can stop looking at.
        </span>
      </p>
    </section>
  );
}
