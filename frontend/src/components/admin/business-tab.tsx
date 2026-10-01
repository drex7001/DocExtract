import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { api, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { errorMessage } from "@/lib/errors";
import { formatCount, formatRatio, formatUsd, formatUsdAmount } from "@/lib/format";

function Kpi({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <Card className="gap-2 py-4">
      <CardHeader className="px-4">
        <CardDescription>{label}</CardDescription>
        <CardTitle className="text-2xl tabular-nums">{value}</CardTitle>
      </CardHeader>
      {hint && <CardContent className="px-4 text-xs text-muted-foreground">{hint}</CardContent>}
    </Card>
  );
}

function OrgLink({ id, name }: { id: string; name: string }) {
  return (
    <Link to="/admin/orgs/$orgId" params={{ orgId: id }} className="underline underline-offset-4">
      {name}
    </Link>
  );
}

/** Business (§15.2): plans, MRR, churn, conversion, the busiest organizations and LLM cost margins. */
export function BusinessTab() {
  const business = useQuery({
    queryKey: ["admin", "business"],
    queryFn: async () => unwrap(await api.GET("/api/internal/admin/business")),
  });
  const data = business.data;
  if (business.isError) {
    return <FormError message={errorMessage(business.error)} />;
  }
  if (!data) {
    return <p className="text-sm text-muted-foreground">Loading…</p>;
  }
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Kpi label="MRR" value={formatUsd(data.mrr_usd)} hint="Annual plans ÷ 12" />
        <Kpi label="Organizations" value={formatCount(data.organizations)} />
        <Kpi label="Active subscriptions" value={formatCount(data.active_subscriptions)} />
        <Kpi
          label="Churn, 30 days"
          value={formatRatio(data.churn_30d)}
          hint={`${data.canceled_30d} canceled`}
        />
        <Kpi
          label="Free → paid, 30 days"
          value={formatRatio(data.created_30d ? data.converted_30d / data.created_30d : null)}
          hint={`${data.converted_30d} of ${data.created_30d} new organizations`}
        />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>By plan</CardTitle>
          </CardHeader>
          <CardContent>
            <Table aria-label="Organizations by plan">
              <TableHeader>
                <TableRow>
                  <TableHead>Plan</TableHead>
                  <TableHead className="text-right">Organizations</TableHead>
                  <TableHead className="text-right">MRR</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.by_plan.map((row) => (
                  <TableRow key={row.plan}>
                    <TableCell className="capitalize">{row.plan}</TableCell>
                    <TableCell className="text-right tabular-nums">{row.organizations}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {formatUsd(row.mrr_usd)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Top organizations by pages</CardTitle>
            <CardDescription>Last 30 days.</CardDescription>
          </CardHeader>
          <CardContent>
            <Table aria-label="Top organizations by pages">
              <TableHeader>
                <TableRow>
                  <TableHead>Organization</TableHead>
                  <TableHead>Plan</TableHead>
                  <TableHead className="text-right">Pages</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.top_by_pages.map((row) => (
                  <TableRow key={row.id}>
                    <TableCell>
                      <OrgLink id={row.id} name={row.name} />
                    </TableCell>
                    <TableCell className="capitalize">{row.plan}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {formatCount(row.pages)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>
      <Card>
        <CardHeader>
          <CardTitle>Margin per organization</CardTitle>
          <CardDescription>
            Last 30 days: the plan's monthly value plus top-ups against LLM cost. Flagged above 50 %
            of revenue, or any cost without revenue.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Table aria-label="Margin per organization">
            <TableHeader>
              <TableRow>
                <TableHead>Organization</TableHead>
                <TableHead>Plan</TableHead>
                <TableHead className="text-right">Revenue</TableHead>
                <TableHead className="text-right">LLM cost</TableHead>
                <TableHead className="text-right">Cost share</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.margins.map((row) => (
                <TableRow key={row.id}>
                  <TableCell>
                    <OrgLink id={row.id} name={row.name} />
                  </TableCell>
                  <TableCell className="capitalize">{row.plan}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatUsd(row.revenue_usd)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatUsdAmount(row.llm_cost_usd)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatRatio(row.cost_share)}
                  </TableCell>
                  <TableCell>{row.flagged && <Badge>Check</Badge>}</TableCell>
                </TableRow>
              ))}
              {data.margins.length === 0 && (
                <TableRow>
                  <TableCell colSpan={6} className="text-center text-muted-foreground">
                    No revenue or LLM cost in the last 30 days.
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
