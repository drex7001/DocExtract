import { queryOptions, useQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import type { ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { api, orgHeader, type Overview, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useMeta } from "@/hooks/use-meta";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import { formatDay, formatPeriod, formatSeconds, formatShare } from "@/lib/format";

export const Route = createFileRoute("/_authed/o/$slug/")({
  component: OverviewPage,
});

function overviewQuery(slug: string) {
  return queryOptions({
    queryKey: ["overview", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/overview", { params: orgHeader(slug) })),
    refetchInterval: 30 * 1000,
  });
}

function Metric({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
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

function Trend({ trend }: { trend: Overview["trend"] }) {
  const rows = trend.map((day) => ({
    day: formatDay(day.date),
    Completed: day.auto_completed,
    "Needs review": day.needs_review,
    Failed: day.failed,
  }));
  return (
    <div className="h-64 w-full" aria-label="Documents per day, last 30 days" role="img">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} className="stroke-border" />
          <XAxis
            dataKey="day"
            tick={{ fontSize: 11 }}
            interval="preserveStartEnd"
            minTickGap={16}
          />
          <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
          <Tooltip cursor={{ fillOpacity: 0.08 }} />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <Bar dataKey="Completed" stackId="d" fill="oklch(0.65 0.15 155)" />
          <Bar dataKey="Needs review" stackId="d" fill="oklch(0.78 0.15 80)" />
          <Bar dataKey="Failed" stackId="d" fill="oklch(0.62 0.2 25)" />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

function OverviewPage() {
  const { org, slug, can } = useOrg();
  const meta = useMeta();
  const overview = useQuery(overviewQuery(slug));
  const data = overview.data;
  const period = data?.period;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Overview</h1>
          <p className="text-sm text-muted-foreground">
            {org.name}
            {period && <> · this period {formatPeriod(period.start, period.end)} (UTC)</>}
          </p>
        </div>
        {can("documents:work") && (
          <div className="flex gap-2">
            <Button asChild variant="outline">
              <Link to="/o/$slug/review" params={{ slug }}>
                Review queue{data ? ` (${data.review_queue})` : ""}
              </Link>
            </Button>
            <Button asChild>
              <Link to="/o/$slug/upload" params={{ slug }}>
                Upload
              </Link>
            </Button>
          </div>
        )}
      </div>

      {overview.isError && <FormError message={errorMessage(overview.error)} />}

      {data && period && (
        <>
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Metric
              label="Documents this period"
              value={period.documents}
              hint={`${period.pages} pages processed`}
            />
            <Metric
              label="Pages used"
              value={period.pages_used}
              hint={
                period.unlimited ? (
                  "Unlimited on this instance"
                ) : (
                  <>
                    of {period.pages_included ?? 0} included · {period.credits_remaining ?? 0} pages
                    left
                    {can("billing:read") && (
                      <>
                        {" · "}
                        <Link
                          to="/o/$slug/billing"
                          params={{ slug }}
                          className="underline underline-offset-4"
                        >
                          Billing
                        </Link>
                      </>
                    )}
                  </>
                )
              }
            />
            <Metric
              label="Auto-completed"
              value={formatShare(period.auto_completed, period.documents)}
              hint="No human review needed"
            />
            <Metric
              label="Failure rate"
              value={formatShare(period.failed, period.documents)}
              hint={`${period.failed} failed · failures are never charged`}
            />
          </div>
          <div className="grid gap-4 lg:grid-cols-[1fr_16rem]">
            <Card>
              <CardHeader>
                <CardTitle>Last 30 days</CardTitle>
                <CardDescription>
                  Processed documents per day (UTC) by outcome ·{" "}
                  <Link
                    to="/o/$slug/usage"
                    params={{ slug }}
                    className="underline underline-offset-4"
                  >
                    Usage
                  </Link>{" "}
                  ·{" "}
                  <Link
                    to="/o/$slug/quality"
                    params={{ slug }}
                    className="underline underline-offset-4"
                  >
                    Quality
                  </Link>
                </CardDescription>
              </CardHeader>
              <CardContent>
                <Trend trend={data.trend} />
              </CardContent>
            </Card>
            <div className="flex flex-col gap-4">
              <Metric
                label="Waiting for review"
                value={data.review_queue}
                hint={
                  data.review_queue > 0 && can("documents:work") ? (
                    <Link
                      to="/o/$slug/review"
                      params={{ slug }}
                      className="underline underline-offset-4"
                    >
                      Open the review queue
                    </Link>
                  ) : (
                    "Nothing to review"
                  )
                }
              />
              <Metric label="In progress" value={data.in_progress} hint="Queued or processing" />
              <Metric
                label="Processing time"
                value={formatSeconds(data.processing_time.p50_s, data.processing_time.runs)}
                hint={
                  data.processing_time.runs > 0
                    ? `median this period · 95 % within ${formatSeconds(data.processing_time.p95_s, data.processing_time.runs)}`
                    : "Upload to result, once documents finish"
                }
              />
            </div>
          </div>
        </>
      )}
      {overview.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}

      <Card className="max-w-xl">
        <CardHeader>
          <CardTitle>Instance</CardTitle>
          <CardDescription>What this DocExtract server reports about itself.</CardDescription>
        </CardHeader>
        <CardContent>
          {meta.isError && (
            <p role="alert" className="text-sm text-destructive">
              Could not reach the API: {meta.error.message}
            </p>
          )}
          {meta.data && (
            <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 text-sm">
              <dt className="text-muted-foreground">Version</dt>
              <dd>{meta.data.version}</dd>
              <dt className="text-muted-foreground">Edition</dt>
              <dd className="capitalize">{meta.data.edition}</dd>
              <dt className="text-muted-foreground">Deployment</dt>
              <dd>{meta.data.deployment_mode === "cloud" ? "Cloud" : "Self-hosted"}</dd>
              <dt className="text-muted-foreground">Your role</dt>
              <dd className="capitalize">{org.role}</dd>
            </dl>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
