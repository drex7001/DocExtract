import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { Check } from "lucide-react";
import { useState } from "react";

import { api, type Billing, type BillingPlan, unwrap } from "@/api/client";
import { ErrorNotice } from "@/components/billing/error-notice";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useOrg } from "@/hooks/use-org";
import { errorCode, errorMessage } from "@/lib/errors";
import { formatCount, formatDate, formatUsd } from "@/lib/format";
import { FEATURE_LABELS } from "@/lib/plan";

type Interval = "month" | "year";

function limitText(
  value: number | null | undefined,
  unit: string,
  unlimited = `Unlimited ${unit}`,
) {
  return value == null ? unlimited : `${formatCount(value)} ${unit}`;
}

function PlanCard({
  plan,
  interval,
  current,
  action,
}: {
  plan: BillingPlan;
  interval: Interval;
  current: boolean;
  action: React.ReactNode;
}) {
  const annual = interval === "year" && plan.annual_price_usd != null;
  return (
    <Card className={current ? "border-primary" : undefined} aria-label={`${plan.name} plan`}>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <CardTitle>{plan.name}</CardTitle>
          {current && <Badge>Current</Badge>}
        </div>
        <CardDescription>
          <span className="text-2xl font-semibold text-foreground tabular-nums">
            {formatUsd(annual ? (plan.annual_price_usd ?? "0") : plan.monthly_price_usd)}
          </span>{" "}
          {annual ? "per year · 2 months free" : "per month"}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-3 text-sm">
        <ul className="flex flex-col gap-1.5">
          <li>
            <span className="font-medium">{formatCount(plan.included_pages)} pages</span> every
            month
          </li>
          <li>{limitText(plan.limits.members, "members")}</li>
          <li>{limitText(plan.limits.custom_templates, "custom templates")}</li>
          <li>
            {limitText(plan.limits.retention_days, "days retention", "Keep documents forever")}
          </li>
          <li>{plan.limits.concurrency ?? "—"} documents processed at once</li>
          {plan.topup_pages != null && plan.topup_price_usd != null && (
            <li className="text-muted-foreground">
              Top-ups: {formatCount(plan.topup_pages)} pages for {formatUsd(plan.topup_price_usd)}
            </li>
          )}
          {plan.features.map((feature) => (
            <li key={feature} className="flex items-center gap-1.5">
              <Check className="size-4 text-emerald-600 dark:text-emerald-400" aria-hidden />
              {FEATURE_LABELS[feature] ?? feature}
            </li>
          ))}
        </ul>
        <div className="mt-auto pt-2">{action}</div>
      </CardContent>
    </Card>
  );
}

/** The plans for sale: subscribe (checkout), upgrade now, downgrade at the next renewal (D-037). */
export function PlanPicker({ billing }: { billing: Billing }) {
  const { slug, params, can } = useOrg();
  const queryClient = useQueryClient();
  const router = useRouter();
  const subscription = billing.subscription;
  const [interval, setInterval] = useState<Interval>(subscription?.interval ?? "month");
  const [pending, setPending] = useState<{ plan: BillingPlan; upgrade: boolean } | null>(null);
  const manage = can("billing:manage");
  const tiers = new Map(billing.plans.map((plan) => [plan.key, plan.tier]));
  const currentTier = tiers.get(subscription?.plan ?? billing.plan.plan) ?? 0;

  const checkout = useMutation({
    mutationFn: async (plan: string) =>
      unwrap(
        await api.POST("/api/internal/org/billing/checkout", { params, body: { plan, interval } }),
      ),
    onSuccess: ({ url }) => {
      globalThis.location.assign(url);
    },
  });
  const change = useMutation({
    mutationFn: async (plan: string) =>
      unwrap(
        await api.POST("/api/internal/org/billing/change-plan", {
          params,
          body: { plan, interval },
        }),
      ),
    onSuccess: (next) => {
      queryClient.setQueryData(["billing", slug], next);
      void queryClient
        .invalidateQueries({ queryKey: ["org", slug] })
        .then(() => router.invalidate());
      setPending(null);
    },
  });

  function actionFor(plan: BillingPlan) {
    const available = interval === "year" ? plan.annual : plan.monthly;
    if (subscription && subscription.plan === plan.key && subscription.interval === interval) {
      return (
        <Button variant="outline" className="w-full" disabled>
          Your plan
        </Button>
      );
    }
    if (!available) {
      return (
        <Button variant="outline" className="w-full" disabled>
          Not available {interval === "year" ? "annually" : "monthly"}
        </Button>
      );
    }
    if (!subscription) {
      return (
        <Button
          className="w-full"
          disabled={!manage || checkout.isPending}
          onClick={() => {
            checkout.mutate(plan.key);
          }}
        >
          Choose {plan.name}
        </Button>
      );
    }
    const upgrade =
      plan.tier > currentTier ||
      (plan.tier === currentTier && subscription.interval === "month" && interval === "year");
    return (
      <Button
        variant={upgrade ? "default" : "outline"}
        className="w-full"
        disabled={!manage || subscription.status !== "active"}
        onClick={() => {
          change.reset();
          setPending({ plan, upgrade });
        }}
      >
        {upgrade ? "Upgrade" : "Downgrade"} to {plan.name}
      </Button>
    );
  }

  return (
    <section className="flex flex-col gap-4" aria-labelledby="plans-heading">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 id="plans-heading" className="text-lg font-semibold">
            Plans
          </h2>
          <p className="text-sm text-muted-foreground">
            Included pages are granted every month and don't roll over. Failed documents are never
            charged.
          </p>
        </div>
        <Tabs
          value={interval}
          onValueChange={(value) => {
            setInterval(value === "year" ? "year" : "month");
          }}
        >
          <TabsList aria-label="Billing interval">
            <TabsTrigger value="month">Monthly</TabsTrigger>
            <TabsTrigger value="year">Annually</TabsTrigger>
          </TabsList>
        </Tabs>
      </div>
      {!manage && <p className="text-sm text-muted-foreground">Only owners can change the plan.</p>}
      <ErrorNotice error={checkout.error} />
      <div className="grid gap-4 md:grid-cols-3">
        {billing.plans.map((plan) => (
          <PlanCard
            key={plan.key}
            plan={plan}
            interval={interval}
            current={(subscription?.plan ?? billing.plan.plan) === plan.key}
            action={actionFor(plan)}
          />
        ))}
      </div>
      <ConfirmDialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) {
            setPending(null);
          }
        }}
        title={
          pending?.upgrade
            ? `Upgrade to ${pending.plan.name}`
            : `Downgrade to ${pending?.plan.name ?? ""}`
        }
        description={
          pending?.upgrade ? (
            <>
              The new plan applies now. The payment method on file is charged the prorated
              difference for the rest of this billing period, and the extra included pages for the
              rest of the period are added at once.
            </>
          ) : (
            <>
              The {pending?.plan.name} plan starts at the next renewal
              {subscription?.current_period_end
                ? ` (${formatDate(subscription.current_period_end)})`
                : ""}
              . Until then you keep the current plan, its limits and its pages; nothing is refunded.
            </>
          )
        }
        confirmLabel={pending?.upgrade ? "Upgrade now" : "Schedule downgrade"}
        pending={change.isPending}
        error={change.error ? errorMessage(change.error) : null}
        errorCode={errorCode(change.error)}
        onConfirm={() => {
          if (pending) {
            change.mutate(pending.plan.key);
          }
        }}
      />
    </section>
  );
}
