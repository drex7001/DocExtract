import { Check } from "lucide-react";

import { cn } from "@/lib/utils";

const STEPS = ["Account", "Confirm email", "Organization"];

/** Where a new user is on the way from the front page to their dashboard. */
export function SignupSteps({ current }: { current: number }) {
  return (
    <ol aria-label="Getting started" className="flex w-full max-w-sm items-center gap-2 text-xs">
      {STEPS.map((step, index) => (
        <li
          key={step}
          aria-current={index === current ? "step" : undefined}
          className={cn(
            "flex min-w-0 flex-1 items-center gap-1.5",
            index === current ? "font-medium text-foreground" : "text-muted-foreground",
          )}
        >
          <span
            className={cn(
              "grid size-5 shrink-0 place-items-center rounded-full border text-[10px] font-semibold",
              index < current && "border-foreground bg-foreground text-background",
              index === current && "border-foreground",
            )}
          >
            {index < current ? <Check className="size-3" aria-label="done" /> : index + 1}
          </span>
          <span className="truncate">{step}</span>
        </li>
      ))}
    </ol>
  );
}
