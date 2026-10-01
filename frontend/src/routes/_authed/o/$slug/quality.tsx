import { useQuery } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { Fragment, useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { api, type Quality, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { NativeSelect } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import { formatCount, formatDay, formatShare } from "@/lib/format";

const RANGES = [7, 30, 90] as const;

export const Route = createFileRoute("/_authed/o/$slug/quality")({
  validateSearch: (search: Record<string, unknown>): { days?: number } => ({
    days: RANGES.find((days) => days === Number(search.days)),
  }),
  component: QualityPage,
});

/** The share of extracted values reviewers kept as they were. */
function accepted(extracted: number, corrected: number): string {
  return formatShare(extracted - corrected, extracted);
}

function Trend({ trend }: { trend: Quality["trend"] }) {
  const rows = trend.map((day) => ({
    day: formatDay(day.date),
    "Corrected %":
      day.extracted > 0 ? Math.round((day.corrected * 1000) / day.extracted) / 10 : null,
  }));
  return (
    <div
      className="h-56 w-full"
      role="img"
      aria-label="Share of extracted values corrected per day"
    >
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} className="stroke-border" />
          <XAxis
            dataKey="day"
            tick={{ fontSize: 11 }}
            interval="preserveStartEnd"
            minTickGap={16}
          />
          <YAxis tick={{ fontSize: 11 }} unit="%" allowDecimals={false} />
          <Tooltip />
          <Line
            type="monotone"
            dataKey="Corrected %"
            stroke="oklch(0.62 0.2 25)"
            strokeWidth={2}
            dot={false}
            connectNulls
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

/** Quality (§15.1): how often reviewers correct each template's fields — where extraction is weakest. */
function QualityPage() {
  const { slug, params } = useOrg();
  const { days = 30 } = Route.useSearch();
  const navigate = Route.useNavigate();
  const [open, setOpen] = useState<string | null>(null);
  const quality = useQuery({
    queryKey: ["quality", slug, days],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/org/quality", { params: { ...params, query: { days } } }),
      ),
  });
  const data = quality.data;
  const extracted = data?.templates.reduce((sum, template) => sum + template.extracted, 0) ?? 0;
  const corrected = data?.templates.reduce((sum, template) => sum + template.corrected, 0) ?? 0;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Quality</h1>
          <p className="text-sm text-muted-foreground">
            How often reviewers correct extracted values, by template and field.
          </p>
        </div>
        <NativeSelect
          aria-label="Period"
          value={String(days)}
          onChange={(event) => {
            void navigate({ search: { days: Number(event.target.value) } });
          }}
          className="w-40"
        >
          {RANGES.map((range) => (
            <option key={range} value={range}>
              Last {range} days
            </option>
          ))}
        </NativeSelect>
      </div>
      {quality.isError && <FormError message={errorMessage(quality.error)} />}
      {quality.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {data && (
        <>
          <div className="grid gap-4 lg:grid-cols-[16rem_1fr]">
            <Card className="gap-2">
              <CardHeader>
                <CardDescription>Values accepted without edits</CardDescription>
                <CardTitle className="text-3xl tabular-nums">
                  {accepted(extracted, corrected)}
                </CardTitle>
              </CardHeader>
              <CardContent className="text-xs text-muted-foreground">
                {formatCount(corrected)} of {formatCount(extracted)} extracted values corrected
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>Corrections per day</CardTitle>
                <CardDescription>
                  Share of extracted values changed in review (UTC days).
                </CardDescription>
              </CardHeader>
              <CardContent>
                <Trend trend={data.trend} />
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Most corrected fields</CardTitle>
              <CardDescription>
                Fields with at least 5 extractions, the most corrected first: where to improve the
                template's descriptions or rules.
              </CardDescription>
            </CardHeader>
            <CardContent>
              {data.worst_fields.length === 0 ? (
                <p className="text-sm text-muted-foreground">No corrections in this period.</p>
              ) : (
                <ol className="flex flex-col gap-1.5 text-sm" aria-label="Most corrected fields">
                  {data.worst_fields.map((field) => (
                    <li
                      key={`${field.template}-${field.path}`}
                      className="flex flex-wrap justify-between gap-2"
                    >
                      <span>
                        <code>{field.path}</code>{" "}
                        <span className="text-muted-foreground">· {field.template_name}</span>
                      </span>
                      <span className="tabular-nums">
                        {formatShare(field.corrected, field.extracted)} corrected ({field.corrected}{" "}
                        of {field.extracted})
                      </span>
                    </li>
                  ))}
                </ol>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>By template</CardTitle>
              <CardDescription>Open a template to see each field.</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto rounded-lg border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Template</TableHead>
                      <TableHead className="text-right">Extracted values</TableHead>
                      <TableHead className="text-right">Corrected</TableHead>
                      <TableHead className="text-right">Accepted as extracted</TableHead>
                      <TableHead />
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.templates.map((template) => (
                      <Fragment key={template.key}>
                        <TableRow>
                          <TableCell>
                            {template.name}{" "}
                            <span className="text-xs text-muted-foreground">({template.key})</span>
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {formatCount(template.extracted)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {formatCount(template.corrected)}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {accepted(template.extracted, template.corrected)}
                          </TableCell>
                          <TableCell className="text-right">
                            <Button
                              variant="ghost"
                              size="sm"
                              aria-expanded={open === template.key}
                              onClick={() => {
                                setOpen(open === template.key ? null : template.key);
                              }}
                            >
                              {open === template.key ? "Hide fields" : "Fields"}
                            </Button>
                          </TableCell>
                        </TableRow>
                        {open === template.key &&
                          template.fields.map((field) => (
                            <TableRow key={field.path} className="bg-muted/30">
                              <TableCell className="pl-8">
                                <code className="text-xs">{field.path}</code>
                              </TableCell>
                              <TableCell className="text-right tabular-nums">
                                {formatCount(field.extracted)}
                              </TableCell>
                              <TableCell className="text-right tabular-nums">
                                {formatCount(field.corrected)}
                              </TableCell>
                              <TableCell className="text-right tabular-nums">
                                {accepted(field.extracted, field.corrected)}
                              </TableCell>
                              <TableCell />
                            </TableRow>
                          ))}
                      </Fragment>
                    ))}
                    {data.templates.length === 0 && (
                      <TableRow>
                        <TableCell colSpan={5} className="text-center text-muted-foreground">
                          Nothing extracted in this period.
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
              </div>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
