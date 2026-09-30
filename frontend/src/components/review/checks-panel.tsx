import { CircleAlert, CircleCheck, CircleMinus, TriangleAlert } from "lucide-react";

import type { CheckOut, ValidationOut } from "@/api/client";
import { cn } from "@/lib/utils";

function CheckRow({ check, onFocus }: { check: CheckOut; onFocus: (path: string) => void }) {
  const failed = !check.passed;
  const Icon = check.skipped
    ? CircleMinus
    : !failed
      ? CircleCheck
      : check.severity === "warning"
        ? TriangleAlert
        : CircleAlert;
  return (
    <li className="flex items-start gap-2 py-1.5 text-sm">
      <Icon
        aria-hidden
        className={cn(
          "mt-0.5 size-4 shrink-0",
          check.skipped && "text-muted-foreground",
          !failed && !check.skipped && "text-emerald-600",
          failed && check.severity === "warning" && "text-amber-600",
          failed && check.severity !== "warning" && "text-destructive",
        )}
      />
      <div className="min-w-0 flex-1">
        <span className="font-medium">{check.rule}</span>
        {check.skipped && <span className="text-muted-foreground"> · skipped</span>}
        {failed && (
          <span className="text-muted-foreground">
            {" "}
            · {check.severity === "warning" ? "warning" : "error"}
          </span>
        )}
        {check.detail && (
          <p className="text-xs break-words text-muted-foreground">{check.detail}</p>
        )}
      </div>
      {failed && check.field && (
        <button
          type="button"
          className="shrink-0 text-xs underline underline-offset-4"
          onClick={() => {
            onFocus(check.field ?? "");
          }}
        >
          {check.field}
        </button>
      )}
    </li>
  );
}

/** The template's checks on the current data — failing first (Appendix D: failing fields highlighted). */
export function ChecksPanel({
  validation,
  problems,
  onFocus,
  live,
}: {
  validation: ValidationOut | null | undefined;
  problems: string[];
  onFocus: (path: string) => void;
  live: boolean;
}) {
  if (problems.length > 0) {
    return (
      <div
        role="alert"
        className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm"
      >
        <p className="font-medium text-destructive">The data doesn't fit the template:</p>
        <ul className="mt-1 list-disc pl-5">
          {problems.map((problem) => (
            <li key={problem}>{problem}</li>
          ))}
        </ul>
      </div>
    );
  }
  if (!validation) {
    return <p className="text-sm text-muted-foreground">No validation yet.</p>;
  }
  const failing = validation.checks.filter((check) => !check.passed);
  const rest = validation.checks.filter((check) => check.passed);
  const errors = failing.filter((check) => check.severity !== "warning").length;
  return (
    <div className="flex flex-col gap-2" aria-live="polite">
      <p
        className={cn(
          "text-sm font-medium",
          validation.passed ? "text-emerald-700" : "text-destructive",
        )}
      >
        {validation.passed
          ? "All checks pass"
          : `${errors} ${errors === 1 ? "error" : "errors"}, ${failing.length - errors} ${
              failing.length - errors === 1 ? "warning" : "warnings"
            }${validation.missing_required.length ? `, ${validation.missing_required.length} required missing` : ""}`}
        {live && <span className="font-normal text-muted-foreground"> · checked as you edit</span>}
      </p>
      {validation.missing_required.length > 0 && (
        <ul className="flex flex-col gap-1 text-sm">
          {validation.missing_required.map((path) => (
            <li key={path} className="flex items-center gap-2">
              <CircleAlert aria-hidden className="size-4 text-destructive" />
              <span>
                <span className="font-medium">missing_required</span>{" "}
                <button
                  type="button"
                  className="text-xs underline underline-offset-4"
                  onClick={() => {
                    onFocus(path);
                  }}
                >
                  {path}
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      <ul className="divide-y">
        {[...failing, ...rest].map((check, index) => (
          <CheckRow
            key={`${check.rule}-${check.field ?? ""}-${index}`}
            check={check}
            onFocus={onFocus}
          />
        ))}
      </ul>
    </div>
  );
}
