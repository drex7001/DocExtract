import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { FormError } from "@/components/auth-page";
import { useMeta } from "@/hooks/use-meta";
import { useOrg } from "@/hooks/use-org";
import { errorCode, errorMessage } from "@/lib/errors";
import { isPlanErrorCode } from "@/lib/plan";

/** Where to go when the plan is what stands in the way: Billing for those who manage it. */
export function UpgradeHint({ code }: { code: string | null | undefined }) {
  const meta = useMeta();
  const { slug, can } = useOrg();
  if (!meta.data?.billing.enabled || !isPlanErrorCode(code)) {
    return null;
  }
  if (!can("billing:read")) {
    return (
      <p className="text-xs text-muted-foreground">
        Ask an owner of the organization to upgrade the plan or buy more pages.
      </p>
    );
  }
  return (
    <Link
      to="/o/$slug/billing"
      params={{ slug }}
      className="text-sm font-medium underline underline-offset-4"
    >
      {code === "insufficient_credits" ? "Buy pages or upgrade" : "See plans"}
    </Link>
  );
}

/**
 * An API error as a form error; plan limits, missing features and missing credits (403/402, D-037) also
 * link to Billing. Pass `error`, or a stored `message` and `code`.
 */
export function ErrorNotice({
  error,
  message,
  code,
}: {
  error?: unknown;
  message?: string | null;
  code?: string | null;
}) {
  const text = message ?? (error ? errorMessage(error) : null);
  if (!text) {
    return null;
  }
  return (
    <div className="flex flex-col gap-1">
      <FormError message={text} />
      <UpgradeHint code={code ?? errorCode(error)} />
    </div>
  );
}

/** Shown where a feature isn't in the organization's plan (the action is disabled next to it). */
export function PlanNotice({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-dashed px-3 py-2 text-sm text-muted-foreground">
      <span>{children}</span>
      <UpgradeHint code="feature_not_in_plan" />
    </div>
  );
}
