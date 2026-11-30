import { cn } from "@/lib/utils";

/** The DocExtract mark: a page with a tick. Takes the current text colour. */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 26 26" aria-hidden="true" className={cn("size-6 shrink-0", className)}>
      <rect
        x="3"
        y="2"
        width="15"
        height="20"
        rx="2"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
      />
      <path d="M7 8h7M7 12h5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <path
        d="M14 17l3 3 6-7"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
