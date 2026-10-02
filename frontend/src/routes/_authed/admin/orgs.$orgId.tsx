import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link, notFound, useNavigate } from "@tanstack/react-router";
import { type SubmitEvent, useState } from "react";

import { type AdminOrgDetail, api, unwrap } from "@/api/client";
import { AppShell } from "@/components/app-shell";
import { FormError, Notice } from "@/components/auth-page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DomainToolCard } from "@/components/admin/licence-card";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useMeta } from "@/hooks/use-meta";
import { errorMessage } from "@/lib/errors";
import { formatCount, formatDate, formatDateTime, formatUsdAmount, plural } from "@/lib/format";
import { formText } from "@/lib/forms";

export const Route = createFileRoute("/_authed/admin/orgs/$orgId")({
  beforeLoad: ({ context }) => {
    if (!context.user.is_platform_admin) {
      throw notFound();
    }
  },
  component: AdminOrgPage,
});

function detailKey(orgId: string) {
  return ["admin", "org", orgId];
}

function CreditsCard({ org }: { org: AdminOrgDetail }) {
  const queryClient = useQueryClient();
  const adjust = useMutation({
    mutationFn: async (body: { pages: number; note: string }) =>
      unwrap(
        await api.POST("/api/internal/admin/orgs/{org_id}/credits", {
          params: { path: { org_id: org.id } },
          body,
        }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: detailKey(org.id) }),
  });
  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    adjust.mutate({ pages: Number(formText(form, "pages")), note: formText(form, "note") });
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle>Page credits</CardTitle>
        <CardDescription>
          {org.billing
            ? `${formatCount(org.balance ?? 0)} pages left`
            : "This instance has no billing: nothing is limited."}
        </CardDescription>
      </CardHeader>
      {org.billing && (
        <CardContent className="flex flex-col gap-3">
          <ul className="flex flex-col gap-1 text-sm">
            {org.lots.map((lot) => (
              <li
                key={`${lot.kind}-${lot.expires_at ?? "never"}-${lot.pages}`}
                className="flex justify-between gap-2"
              >
                <span>
                  {lot.kind}
                  {lot.note ? ` · ${lot.note}` : ""}
                </span>
                <span className="text-muted-foreground tabular-nums">
                  {formatCount(lot.remaining)} of {formatCount(lot.pages)} ·{" "}
                  {lot.expires_at ? `expires ${formatDate(lot.expires_at)}` : "never expires"}
                </span>
              </li>
            ))}
          </ul>
          <form className="flex flex-wrap items-end gap-2" onSubmit={onSubmit}>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="pages">Pages (+/−)</Label>
              <Input id="pages" name="pages" type="number" required className="w-32" />
            </div>
            <div className="flex min-w-60 flex-1 flex-col gap-1.5">
              <Label htmlFor="note">Note (the organization sees it)</Label>
              <Input id="note" name="note" required minLength={3} maxLength={500} />
            </div>
            <Button type="submit" variant="outline" disabled={adjust.isPending}>
              Adjust credits
            </Button>
          </form>
          {adjust.isSuccess && (
            <Notice>Balance now {formatCount(adjust.data.balance)} pages.</Notice>
          )}
          <FormError message={adjust.error ? errorMessage(adjust.error) : null} />
        </CardContent>
      )}
    </Card>
  );
}

function PlanCard({ org }: { org: AdminOrgDetail }) {
  const queryClient = useQueryClient();
  const [overrides, setOverrides] = useState(JSON.stringify(org.plan_overrides, null, 2));
  const [problem, setProblem] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: async (body: { plan: string; overrides: Record<string, unknown> }) =>
      unwrap(
        await api.PUT("/api/internal/admin/orgs/{org_id}/plan", {
          params: { path: { org_id: org.id } },
          body,
        }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: detailKey(org.id) }),
  });
  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    let parsed: unknown;
    try {
      parsed = JSON.parse(overrides.trim() || "{}");
    } catch {
      setProblem("Overrides must be a JSON object.");
      return;
    }
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      setProblem("Overrides must be a JSON object.");
      return;
    }
    setProblem(null);
    save.mutate({ plan: formText(form, "plan"), overrides: parsed as Record<string, unknown> });
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle>Plan</CardTitle>
        <CardDescription>
          {org.subscription
            ? `${org.subscription.provider} subscription: ${org.subscription.plan}, ${org.subscription.status}, billed ${
                org.subscription.interval === "year" ? "annually" : "monthly"
              }${org.subscription.scheduled_plan ? `, then ${org.subscription.scheduled_plan}` : ""}${
                org.subscription.cancel_at_period_end ? ", ends" : ", renews"
              } ${formatDate(org.subscription.current_period_end)}. Its next event sets the plan it pays for again; overrides stay.`
            : "No subscription."}
          {!org.billing && " This instance has no billing: plans don't limit anything here."}
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form className="flex flex-col gap-3" onSubmit={onSubmit}>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="plan">Plan</Label>
            <NativeSelect id="plan" name="plan" defaultValue={org.plan} className="w-48">
              {org.available_plans.map((key) => (
                <option key={key} value={key}>
                  {key}
                </option>
              ))}
            </NativeSelect>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="overrides">Overrides</Label>
            <Textarea
              id="overrides"
              rows={6}
              className="font-mono text-xs"
              value={overrides}
              onChange={(event) => {
                setOverrides(event.target.value);
              }}
            />
            <p className="text-xs text-muted-foreground">
              <code>included_pages</code>, <code>limits</code> (members, custom_templates,
              retention_days, concurrency, requests_per_min, uploads_per_min; null = unlimited),{" "}
              <code>features</code> (replaces the plan's), <code>monthly_price_usd</code> (revenue).
            </p>
          </div>
          <FormError message={problem ?? (save.error ? errorMessage(save.error) : null)} />
          {save.isSuccess && <Notice>Saved.</Notice>}
          <Button type="submit" className="self-start" disabled={save.isPending}>
            Save plan
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function FailedCard({ org }: { org: AdminOrgDetail }) {
  const queryClient = useQueryClient();
  const requeue = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/internal/admin/orgs/{org_id}/requeue", {
          params: { path: { org_id: org.id } },
          body: { since_hours: 24 * 7, limit: 50 },
        }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: detailKey(org.id) }),
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Failed in the last 7 days</CardTitle>
        <CardDescription>
          Re-queued documents are processed again as a new run (charged like a re-run, released if
          they fail again).
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <Table aria-label="Failed documents">
          <TableHeader>
            <TableRow>
              <TableHead>Document</TableHead>
              <TableHead>Code</TableHead>
              <TableHead>Template</TableHead>
              <TableHead>Failed</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {org.failed_recently.map((document) => (
              <TableRow key={document.id}>
                <TableCell className="font-mono text-xs">{document.id}</TableCell>
                <TableCell>
                  <code>{document.failure_code ?? "—"}</code>
                </TableCell>
                <TableCell>{document.template}</TableCell>
                <TableCell className="whitespace-nowrap">
                  {formatDateTime(document.completed_at)}
                </TableCell>
              </TableRow>
            ))}
            {org.failed_recently.length === 0 && (
              <TableRow>
                <TableCell colSpan={4} className="text-center text-muted-foreground">
                  No failures.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
        {org.failed_recently.length > 0 && (
          <Button
            variant="outline"
            className="self-start"
            disabled={requeue.isPending}
            onClick={() => {
              requeue.mutate();
            }}
          >
            Re-queue failed documents
          </Button>
        )}
        {requeue.data && (
          <Notice>
            Re-queued {requeue.data.requeued.length}
            {requeue.data.skipped.length > 0
              ? `; skipped ${requeue.data.skipped.map((item) => `${item.id} (${item.reason})`).join(", ")}`
              : ""}
            .
          </Notice>
        )}
        <FormError message={requeue.error ? errorMessage(requeue.error) : null} />
      </CardContent>
    </Card>
  );
}

/** One organization in the operator console: usage, plan, credits, failures and the operator tools. */
function AdminOrgPage() {
  const { orgId } = Route.useParams();
  const meta = useMeta();
  const navigate = useNavigate();
  const detail = useQuery({
    queryKey: detailKey(orgId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/admin/orgs/{org_id}", { params: { path: { org_id: orgId } } }),
      ),
  });
  const impersonate = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/internal/admin/orgs/{org_id}/impersonate", {
          params: { path: { org_id: orgId } },
        }),
      ),
    onSuccess: ({ slug }) => navigate({ to: "/o/$slug", params: { slug } }),
  });
  const org = detail.data;
  return (
    <AppShell>
      <div className="flex flex-col gap-4">
        <Link
          to="/admin"
          search={{ tab: "orgs" }}
          className="text-sm text-muted-foreground underline underline-offset-4"
        >
          ← Organizations
        </Link>
        {detail.isError && <FormError message={errorMessage(detail.error)} />}
        {org && (
          <>
            <div className="flex flex-wrap items-end justify-between gap-3">
              <div>
                <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
                  {org.name}{" "}
                  <Badge variant="outline" className="capitalize">
                    {org.plan}
                  </Badge>
                </h1>
                <p className="text-sm text-muted-foreground">
                  /o/{org.slug} · {org.id} · created {formatDate(org.created_at)} ·{" "}
                  {plural(org.members, "member")}
                </p>
              </div>
              <Button
                disabled={impersonate.isPending}
                onClick={() => {
                  impersonate.mutate();
                }}
              >
                View as operator (read-only)
              </Button>
            </div>
            <FormError message={impersonate.error ? errorMessage(impersonate.error) : null} />
            <div className="grid grid-cols-3 gap-4">
              <Card className="gap-2 py-4">
                <CardHeader className="px-4">
                  <CardDescription>Documents, 30 days</CardDescription>
                  <CardTitle className="text-2xl tabular-nums">
                    {formatCount(org.documents_30d)}
                  </CardTitle>
                </CardHeader>
              </Card>
              <Card className="gap-2 py-4">
                <CardHeader className="px-4">
                  <CardDescription>Pages, 30 days</CardDescription>
                  <CardTitle className="text-2xl tabular-nums">
                    {formatCount(org.pages_30d)}
                  </CardTitle>
                </CardHeader>
              </Card>
              <Card className="gap-2 py-4">
                <CardHeader className="px-4">
                  <CardDescription>LLM cost, 30 days</CardDescription>
                  <CardTitle className="text-2xl tabular-nums">
                    {formatUsdAmount(org.llm_cost_30d_usd)}
                  </CardTitle>
                </CardHeader>
              </Card>
            </div>
            <div className="grid gap-4 lg:grid-cols-2">
              <PlanCard key={JSON.stringify(org.plan_overrides) + org.plan} org={org} />
              <CreditsCard org={org} />
            </div>
            <FailedCard org={org} />
            {meta.data?.plugins.includes("ee") && <DomainToolCard orgId={orgId} />}
          </>
        )}
        {detail.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      </div>
    </AppShell>
  );
}
