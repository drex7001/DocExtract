import type { ReactNode } from "react";

import { scrollToSection } from "@/lib/motion";
import { cn } from "@/lib/utils";

export function Eyebrow({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p
      className={cn(
        "text-xs font-medium tracking-wider text-muted-foreground uppercase",
        className,
      )}
    >
      {children}
    </p>
  );
}

export function SectionHead({
  eyebrow,
  title,
  children,
  id,
}: {
  eyebrow: string;
  title: string;
  children?: ReactNode;
  id?: string;
}) {
  return (
    <div className="mb-10 grid max-w-3xl gap-4 md:mb-16">
      <Eyebrow>{eyebrow}</Eyebrow>
      <h2
        id={id}
        className="text-3xl font-semibold tracking-tight text-balance md:text-5xl md:leading-[1.08]"
      >
        {title}
      </h2>
      {children && (
        <p className="max-w-2xl text-lg leading-relaxed text-muted-foreground">{children}</p>
      )}
    </div>
  );
}

/** An in-page link: scrolls to the section and leaves the URL alone. */
export function SectionLink({
  to,
  className,
  children,
}: {
  to: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <a
      href={`#${to}`}
      className={className}
      onClick={(event) => {
        event.preventDefault();
        scrollToSection(to);
      }}
    >
      {children}
    </a>
  );
}

/** A check's outcome, coloured like the review screen: passed, failed, warning. */
export function CheckRow({
  tone,
  label,
  children,
}: {
  tone: "ok" | "error" | "warning";
  label: string;
  children?: ReactNode;
}) {
  return (
    <div
      className={cn(
        "grid grid-cols-[22px_minmax(0,1fr)] items-start gap-x-2.5 gap-y-0.5 rounded-lg border px-3 py-2.5 text-xs leading-snug",
        tone === "ok" && "bg-muted/40",
        tone === "error" && "border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950/40",
        tone === "warning" &&
          "border-amber-300 bg-amber-50 dark:border-amber-900 dark:bg-amber-950/40",
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          "row-span-2 grid size-[22px] place-items-center rounded-full font-mono text-[11px] font-bold text-white",
          tone === "ok" && "bg-emerald-600",
          tone === "error" && "bg-red-600",
          tone === "warning" && "bg-amber-600",
        )}
      >
        {tone === "ok" ? "✓" : tone === "error" ? "✕" : "!"}
      </span>
      <b className="text-[13px] font-semibold">{label}</b>
      {children && <span className="text-muted-foreground">{children}</span>}
    </div>
  );
}
