import { type ReactNode, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { prefersReducedMotion } from "@/lib/motion";
import { cn } from "@/lib/utils";

import { SectionHead } from "./parts";

const PROVIDERS = ["OpenAI", "Anthropic", "Google Gemini"];
const ORDINALS = ["1st choice", "2nd choice", "3rd choice"];

interface RouteStep {
  /** Token position along the track, 0–100. */
  at: number;
  line: { text: string; tone: "ok" | "bad" | "dim" };
  provider?: { index: number; outcome: "used" | "skipped" };
}

/** The steps one document takes along the route, given which providers are online. */
function plan(online: boolean[]): RouteStep[] {
  const steps: RouteStep[] = [];
  for (const [index, up] of online.entries()) {
    const at = ((index * 2 + 1) / 6) * 100;
    const name = PROVIDERS[index] ?? "";
    if (!up) {
      steps.push({
        at,
        line: { text: `${name} is down, so it is skipped`, tone: "bad" },
        provider: { index, outcome: "skipped" },
      });
      continue;
    }
    steps.push({
      at,
      line: {
        text:
          index === 0
            ? `${name} read it. Next: the checks.`
            : `${name} read it instead. Next: the checks.`,
        tone: "ok",
      },
      provider: { index, outcome: "used" },
    });
    return steps;
  }
  steps.push({
    at: 100,
    line: {
      text: "Nobody answered. The document waits and tries again for up to a day. Nothing is lost and nothing is charged twice.",
      tone: "bad",
    },
  });
  return steps;
}

export function ProviderRoute() {
  const [online, setOnline] = useState([false, true, true]);
  const [steps, setSteps] = useState<RouteStep[]>([]);
  const [shown, setShown] = useState(0);
  const timers = useRef<number[]>([]);

  useEffect(
    () => () => {
      timers.current.forEach((timer) => {
        window.clearTimeout(timer);
      });
    },
    [],
  );

  const running = shown < steps.length;

  function send() {
    timers.current.forEach((timer) => {
      window.clearTimeout(timer);
    });
    const next = plan(online);
    setSteps(next);
    setShown(0);
    const pace = prefersReducedMotion() ? 0 : 900;
    timers.current = next.map((_, index) =>
      window.setTimeout(
        () => {
          setShown(index + 1);
        },
        150 + index * pace,
      ),
    );
  }

  const visible = steps.slice(0, shown);
  const tokenAt = visible.at(-1)?.at ?? 0;
  const outcomes = new Map<number, "used" | "skipped">();
  for (const step of visible) {
    if (step.provider) {
      outcomes.set(step.provider.index, step.provider.outcome);
    }
  }

  return (
    <section id="providers" className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 md:pb-32">
      <SectionHead
        eyebrow="Reliability"
        title="When an AI provider has a bad day, your invoices don't wait"
      >
        DocExtract can use several AI providers, in an order you choose. If one is slow, down or
        gives an answer that doesn&apos;t fit, the document moves to the next one. Switch providers
        off and send a document.
      </SectionHead>

      <div className="grid gap-6 rounded-2xl border bg-card p-5 shadow-sm sm:p-8">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="text-sm text-muted-foreground">Reading order for invoices</span>
          <Button onClick={send} disabled={running}>
            Send a document
          </Button>
        </div>
        <div className="relative h-10" aria-hidden="true">
          <div className="absolute inset-x-0 top-1/2 h-0.5 bg-border" />
          <div
            className="lp-token absolute top-1/2 -mt-[13px] -ml-0.5 grid h-[26px] w-[34px] place-items-center rounded-[3px] font-mono text-[8px] font-bold shadow-md ring-2 ring-foreground"
            style={{
              left: `${String(tokenAt)}%`,
              background: "var(--paper)",
              color: "var(--paper-ink)",
            }}
          >
            PDF
          </div>
        </div>
        <div className="grid grid-cols-3 gap-2 sm:gap-3">
          {PROVIDERS.map((name, index) => {
            const up = online[index] ?? true;
            const outcome = outcomes.get(index);
            return (
              <div
                key={name}
                className={cn(
                  "grid min-w-0 content-start gap-2.5 rounded-xl border-[1.5px] bg-background p-3 transition-colors sm:p-4",
                  !up && "border-dashed opacity-70",
                  outcome === "used" && "border-emerald-600",
                  outcome === "skipped" && "border-red-500",
                )}
              >
                <span className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
                  {ORDINALS[index]}
                </span>
                <b className="text-sm font-semibold sm:text-base">{name}</b>
                <button
                  type="button"
                  aria-pressed={up}
                  aria-label={`${name} ${up ? "online" : "offline"}`}
                  onClick={() => {
                    setOnline((current) =>
                      current.map((value, i) => (i === index ? !value : value)),
                    );
                  }}
                  className="inline-flex w-fit items-center gap-2 text-xs sm:text-sm"
                >
                  <span
                    className={cn(
                      "relative h-5 w-[34px] shrink-0 rounded-full transition-colors",
                      up ? "bg-emerald-600" : "bg-red-500",
                    )}
                  >
                    <span
                      className={cn(
                        "absolute top-[3px] size-3.5 rounded-full bg-white transition-all",
                        up ? "left-[17px]" : "left-[3px]",
                      )}
                    />
                  </span>
                  {up ? "Online" : "Down"}
                </button>
              </div>
            );
          })}
        </div>
        <div
          className="lp-code min-h-[120px] text-[12.5px] leading-relaxed whitespace-pre-wrap"
          aria-live="polite"
        >
          {visible.length === 0 ? (
            <span className="lp-d">
              The first choice starts switched off. Send a document to see what happens.
            </span>
          ) : (
            visible.map((step) => (
              <div
                key={step.line.text}
                className={cn(
                  step.line.tone === "ok" && "text-emerald-300",
                  step.line.tone === "bad" && "text-red-300",
                  step.line.tone === "dim" && "lp-d",
                )}
              >
                → {step.line.text}
              </div>
            ))
          )}
        </div>
      </div>

      <div className="mt-9 grid gap-6 md:grid-cols-3">
        <Point title="Skips what's failing">
          A provider that keeps failing is set aside for a while and tried again later, so documents
          don&apos;t queue behind it.
        </Point>
        <Point title="Use your own AI account">
          Use ours, or connect your company&apos;s own OpenAI, Anthropic or Gemini account and pay
          them directly.
        </Point>
        <Point title="Know what every page cost">
          Each attempt is recorded with what it cost, and a limit per document stops surprises.
        </Point>
      </div>
    </section>
  );
}

function Point({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="grid content-start gap-1.5">
      <b className="font-semibold">{title}</b>
      <p className="text-[15px] leading-relaxed text-muted-foreground">{children}</p>
    </div>
  );
}
