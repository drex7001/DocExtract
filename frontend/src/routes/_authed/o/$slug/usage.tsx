import { useMutation, useQuery } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { Download } from "lucide-react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { api, unwrap, type UsageReport } from "@/api/client";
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
import { attachmentName, saveBlob } from "@/lib/download";
import { errorMessage } from "@/lib/errors";
import { formatCount, formatDay, plural } from "@/lib/format";

const RANGES = [7, 30, 90, 365] as const;

export const Route = createFileRoute("/_authed/o/$slug/usage")({
  validateSearch: (search: Record<string, unknown>): { days?: number } => ({
    days: RANGES.find((days) => days === Number(search.days)),
  }),
  component: UsagePage,
});

function Breakdown({ title, items }: { title: string; items: UsageReport["by_source"] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent>
        <Table aria-label={title}>
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead className="text-right">Documents</TableHead>
              <TableHead className="text-right">Pages</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((item) => (
              <TableRow key={`${item.key}-${item.name}`}>
                <TableCell className="max-w-48 truncate" title={item.name}>
                  {item.name}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {formatCount(item.documents)}
                </TableCell>
                <TableCell className="text-right tabular-nums">{formatCount(item.pages)}</TableCell>
              </TableRow>
            ))}
            {items.length === 0 && (
              <TableRow>
                <TableCell colSpan={3} className="text-center text-muted-foreground">
                  Nothing in this period.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

/** Usage (§15.1): documents and pages by day, API key, template and source, with a CSV export. */
function UsagePage() {
  const { slug, params } = useOrg();
  const { days = 30 } = Route.useSearch();
  const navigate = Route.useNavigate();
  const usage = useQuery({
    queryKey: ["usage-report", slug, days],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/usage", { params: { ...params, query: { days } } })),
  });
  const exportCsv = useMutation({
    mutationFn: async () => {
      const result = await api.GET("/api/internal/org/usage/export", {
        params: { ...params, query: { days } },
        parseAs: "blob",
      });
      const blob = unwrap(result);
      saveBlob(
        blob,
        attachmentName(result.response.headers.get("Content-Disposition"), "usage.csv"),
      );
    },
  });
  const data = usage.data;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Usage</h1>
          <p className="text-sm text-muted-foreground">
            Documents and pages processed. Billed pages and credits are on the Billing page.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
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
          <Button
            variant="outline"
            disabled={exportCsv.isPending}
            onClick={() => {
              exportCsv.mutate();
            }}
          >
            <Download aria-hidden />
            CSV
          </Button>
        </div>
      </div>
      <FormError message={exportCsv.isError ? errorMessage(exportCsv.error) : null} />
      {usage.isError && <FormError message={errorMessage(usage.error)} />}
      {usage.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {data && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>
                {plural(data.pages, "page")} · {plural(data.documents, "document")}
              </CardTitle>
              <CardDescription>
                Pages processed per day (UTC); a re-run counts again.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <div className="h-64 w-full" role="img" aria-label="Pages processed per day">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={data.days.map((day) => ({ day: formatDay(day.date), Pages: day.pages }))}
                    margin={{ top: 8, right: 8, bottom: 0, left: -16 }}
                  >
                    <CartesianGrid
                      strokeDasharray="3 3"
                      vertical={false}
                      className="stroke-border"
                    />
                    <XAxis
                      dataKey="day"
                      tick={{ fontSize: 11 }}
                      interval="preserveStartEnd"
                      minTickGap={16}
                    />
                    <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                    <Tooltip cursor={{ fillOpacity: 0.08 }} />
                    <Bar dataKey="Pages" fill="oklch(0.55 0.15 255)" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </CardContent>
          </Card>
          <div className="grid gap-4 xl:grid-cols-3">
            <Breakdown title="By API key" items={data.by_api_key} />
            <Breakdown title="By template" items={data.by_template} />
            <Breakdown title="By source" items={data.by_source} />
          </div>
        </>
      )}
    </div>
  );
}
