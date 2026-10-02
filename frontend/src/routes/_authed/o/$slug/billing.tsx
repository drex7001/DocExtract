import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, useNavigate, useRouter } from "@tanstack/react-router";
import { useEffect, useState } from "react";

import { api, type Billing, unwrap } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { AddonsCard } from "@/components/billing/addons-card";
import { CreditsCard, LedgerCard } from "@/components/billing/credits-card";
import { ErrorNotice } from "@/components/billing/error-notice";
import { PlanPicker } from "@/components/billing/plan-picker";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { billingQuery } from "@/hooks/use-billing";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import { formatDate } from "@/lib/format";

type CheckoutOutcome = "success" | "canceled" | "duplicate";

export const Route = createFileRoute("/_authed/o/$slug/billing")({
  validateSearch: (search: Record<string, unknown>): { checkout?: CheckoutOutcome } => ({
    checkout:
      search.checkout === "success" ||
      search.checkout === "canceled" ||
      search.checkout === "duplicate"
        ? search.checkout
        : undefined,
  }),
  component: BillingPage,
});

const STATUS_LABELS: Record<string, string> = {
  active: "Active",
  trialing: "Trial",
  past_due: "Payment due",
  paused: "Paused",
  canceled: "Canceled",
};

function CurrentPlanCard({ billing }: { billing: Billing }) {
  const { slug, params, can } = useOrg();
  const queryClient = useQueryClient();
  const router = useRouter();
  const [confirmCancel, setConfirmCancel] = useState(false);
  const subscription = billing.subscription;
  const scheduled = billing.plans.find((plan) => plan.key === subscription?.scheduled_plan);
  const manage = can("billing:manage");

  function refresh(next: Billing) {
    queryClient.setQueryData(["billing", slug], next);
    void queryClient.invalidateQueries({ queryKey: ["org", slug] }).then(() => router.invalidate());
  }
  const cancel = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/internal/org/billing/cancel", { params })),
    onSuccess: (next) => {
      refresh(next);
      setConfirmCancel(false);
    },
  });
  const resume = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/internal/org/billing/resume", { params })),
    onSuccess: refresh,
  });
  const portal = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/internal/org/billing/portal", { params })),
    onSuccess: ({ url }) => {
      globalThis.open(url, "_blank", "noopener");
    },
  });

  return (
    <Card aria-label="Current plan">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          <span>{billing.plan.plan_name} plan</span>
          {subscription && (
            <Badge variant="outline">
              {STATUS_LABELS[subscription.status] ?? subscription.status} · billed{" "}
              {subscription.interval === "year" ? "annually" : "monthly"}
            </Badge>
          )}
        </CardTitle>
        <CardDescription>
          {subscription?.cancel_at_period_end
            ? `Ends on ${formatDate(subscription.current_period_end)}; the organization then returns to the Free plan.`
            : subscription
              ? `Renews on ${formatDate(subscription.current_period_end)}.`
              : "Every organization starts here. Choose a plan below for more pages and features."}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {scheduled && (
          <Notice>
            Changes to the {scheduled.name} plan at the next renewal (
            {formatDate(subscription?.current_period_end)}).
          </Notice>
        )}
        {subscription?.status === "past_due" && (
          <FormError message="The last payment failed. Update the payment method to keep the plan." />
        )}
        {manage && (
          <div className="flex flex-wrap gap-2">
            {subscription && (
              <Button
                variant="outline"
                disabled={portal.isPending}
                onClick={() => {
                  portal.mutate();
                }}
              >
                Payment method & invoices
              </Button>
            )}
            {subscription?.status === "active" && !subscription.cancel_at_period_end && (
              <Button
                variant="outline"
                onClick={() => {
                  cancel.reset();
                  setConfirmCancel(true);
                }}
              >
                Cancel plan
              </Button>
            )}
            {subscription?.cancel_at_period_end && (
              <Button
                disabled={resume.isPending}
                onClick={() => {
                  resume.mutate();
                }}
              >
                Keep my plan
              </Button>
            )}
          </div>
        )}
        <ErrorNotice error={portal.error ?? resume.error} />
      </CardContent>
      <ConfirmDialog
        open={confirmCancel}
        onOpenChange={setConfirmCancel}
        title="Cancel the plan"
        description={`The ${billing.plan.plan_name} plan stays until ${formatDate(subscription?.current_period_end)}; the organization then returns to the Free plan and what is left of the plan's pages expires. Top-up pages stay valid.`}
        confirmLabel="Cancel at the end of the period"
        destructive
        pending={cancel.isPending}
        error={cancel.error ? errorMessage(cancel.error) : null}
        onConfirm={() => {
          cancel.mutate();
        }}
      />
    </Card>
  );
}

function CheckoutBanner({ outcome }: { outcome: CheckoutOutcome | undefined }) {
  if (outcome === "success") {
    return (
      <Notice>
        Payment received. The plan and pages update as soon as the payment provider confirms it —
        usually within seconds.
      </Notice>
    );
  }
  if (outcome === "duplicate") {
    return <Notice>The organization already has a subscription; nothing was charged again.</Notice>;
  }
  if (outcome === "canceled") {
    return <Notice>Checkout canceled. Nothing was charged.</Notice>;
  }
  return null;
}

/** Billing (Appendix D, §14): plan, page credits and their history, plans for sale, the provider's portal. */
function BillingPage() {
  const { slug } = useOrg();
  const { checkout } = Route.useSearch();
  const navigate = useNavigate();
  const router = useRouter();
  const queryClient = useQueryClient();
  // After a checkout the provider's confirmation arrives asynchronously: look again for a minute.
  const [polling, setPolling] = useState(checkout === "success");
  const billing = useQuery({ ...billingQuery(slug), refetchInterval: polling ? 3000 : false });

  useEffect(() => {
    if (!polling) {
      return;
    }
    const timer = setTimeout(() => {
      setPolling(false);
    }, 60_000);
    return () => {
      clearTimeout(timer);
    };
  }, [polling]);
  useEffect(() => {
    if (checkout === "success" && billing.data?.subscription) {
      void queryClient
        .invalidateQueries({ queryKey: ["org", slug] })
        .then(() => router.invalidate());
    }
  }, [checkout, billing.data?.subscription, queryClient, router, slug]);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Billing</h1>
          <p className="text-sm text-muted-foreground">Plan, page credits and invoices.</p>
        </div>
        {checkout && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              void navigate({ to: "/o/$slug/billing", params: { slug }, search: {} });
            }}
          >
            Dismiss
          </Button>
        )}
      </div>
      <CheckoutBanner outcome={checkout} />
      {billing.data?.provider === "fake" && (
        <Notice>
          Development billing: checkouts complete on a local page and nothing is charged.
        </Notice>
      )}
      {billing.isError && <FormError message={errorMessage(billing.error)} />}
      {billing.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {billing.data && (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            <CurrentPlanCard billing={billing.data} />
            <CreditsCard billing={billing.data} />
          </div>
          <PlanPicker billing={billing.data} />
          <AddonsCard billing={billing.data} />
          <LedgerCard />
        </>
      )}
    </div>
  );
}
