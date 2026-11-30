import { useState } from "react";

import { cn } from "@/lib/utils";

import { SectionHead } from "./parts";

type Mode = "cloud" | "self";

const MODES: Record<
  Mode,
  { label: string; width: number; models: string; storage: string; facts: [string, string][] }
> = {
  cloud: {
    label: "DOCEXTRACT CLOUD",
    width: 452,
    models: "ours, or your own account",
    storage: "ours, or your own bucket",
    facts: [
      [
        "Your files",
        "Kept encrypted with us, or in your company's own cloud storage on larger plans.",
      ],
      ["AI providers", "Ours, chosen and tested, or your company's own account."],
      ["Cost", "Start on the free plan and move up as your volume grows."],
      ["Upkeep", "None. We handle updates, backups and monitoring."],
    ],
  },
  self: {
    label: "YOUR SERVERS",
    width: 692,
    models: "your account, or your own model",
    storage: "your storage",
    facts: [
      ["Your files", "Never leave your network. Use the storage you already run."],
      ["AI providers", "Your OpenAI, Anthropic or Gemini account, or a model you host yourself."],
      [
        "Cost",
        "Free and open source. A paid licence adds single sign-on and other features for large companies.",
      ],
      ["Upkeep", "Your IT team installs it with Docker, following our guide."],
    ],
  },
};

export function DeploySwitch() {
  const [mode, setMode] = useState<Mode>("cloud");
  const current = MODES[mode];

  return (
    <section id="run" className="mx-auto w-full max-w-6xl px-4 pb-24 sm:px-6 md:pb-32">
      <SectionHead eyebrow="Where it runs" title="Use our cloud, or run it on your own servers">
        Same product either way. Everything one company needs to run DocExtract for itself is in the
        free, open-source edition.
      </SectionHead>
      <div
        role="group"
        aria-label="Where DocExtract runs"
        className="inline-grid max-w-full grid-cols-2 rounded-full border bg-muted/50 p-1"
      >
        {(["cloud", "self"] as const).map((value) => (
          <button
            key={value}
            type="button"
            aria-pressed={mode === value}
            onClick={() => {
              setMode(value);
            }}
            className={cn(
              "rounded-full px-4 py-2 text-sm font-medium transition-colors sm:px-5",
              mode === value ? "bg-foreground text-background" : "text-muted-foreground",
            )}
          >
            {value === "cloud" ? "DocExtract Cloud" : "Your own servers"}
          </button>
        ))}
      </div>

      <div className="mt-8 grid items-center gap-8 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,0.8fr)] lg:gap-12">
        <div className="overflow-x-auto">
          <svg
            viewBox="0 0 720 300"
            role="img"
            aria-labelledby="deploy-title"
            className="block h-auto w-full min-w-[520px]"
          >
            <title id="deploy-title">Which parts of DocExtract run where</title>
            <rect
              className="lp-boundary fill-muted/60 stroke-foreground"
              style={{ width: current.width }}
              x="14"
              y="96"
              width={current.width}
              height="196"
              rx="16"
              strokeWidth="1.5"
              strokeDasharray="6 5"
            />
            <text
              x="30"
              y="117"
              className="fill-foreground text-[12px] font-semibold tracking-wider"
            >
              {current.label}
            </text>
            <g className="fill-none stroke-muted-foreground" strokeWidth="1.5">
              <path d="M120 66 C 120 110, 250 150, 270 150" />
              <path d="M360 128 L 360 66" />
              <path d="M300 180 C 300 210, 200 210, 170 232" />
              <path d="M380 180 L 380 232" />
              <path d="M450 154 L 512 154" />
            </g>
            <Node x={30} y={18} title="Your team" sub="uploads and reviews" />
            <Node x={270} y={18} title="AI providers" sub={current.models} />
            <Node x={270} y={128} title="DocExtract" sub="reads · checks · sends" strong />
            <Node x={30} y={232} title="Document files" sub={current.storage} />
            <Node x={270} y={232} title="Database" sub="results and history" />
            <Node x={512} y={128} title="Your system" sub="accounting · ERP · sheets" />
          </svg>
        </div>
        <dl className="m-0">
          {current.facts.map(([term, text]) => (
            <div key={term} className="grid grid-cols-[110px_minmax(0,1fr)] gap-3.5 border-t py-3">
              <dt className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                {term}
              </dt>
              <dd className="m-0 text-[15px]">{text}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}

function Node({
  x,
  y,
  title,
  sub,
  strong = false,
}: {
  x: number;
  y: number;
  title: string;
  sub: string;
  strong?: boolean;
}) {
  return (
    <g>
      <rect
        x={x}
        y={y}
        width="180"
        height="50"
        rx="10"
        strokeWidth="1.5"
        className={strong ? "fill-foreground stroke-foreground" : "fill-card stroke-border"}
      />
      <text
        x={x + 16}
        y={y + 21}
        className={cn("text-[13px] font-semibold", strong ? "fill-background" : "fill-foreground")}
      >
        {title}
      </text>
      <text
        x={x + 16}
        y={y + 38}
        className={cn("text-[10.5px]", strong ? "fill-background/80" : "fill-muted-foreground")}
      >
        {sub}
      </text>
    </g>
  );
}
