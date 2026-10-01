import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";

import { api, type Billing, unwrap } from "@/api/client";
import { ErrorNotice } from "@/components/billing/error-notice";
import { FormError } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { formatCount, formatDate, formatDateTime, formatPeriod, formatUsd } from "@/lib/format";

const LOT_LABELS: Record<string, string> = {
  grant: "Included pages",
  topup: "Top-up",
  adjust: "Adjustment",
};

const ENTRY_LABELS: Record<string, string> = {
  grant: "Granted",
  topup: "Top-up",
  reserve: "Reserved",
  commit: "Charged (the reserved pages)",
  release: "Released (not charged)",
  adjust: "Adjustment",
  expire: "Expired",
};

/** Balance, this period's usage, what the balance is made of, and the top-up pack (§14.4). */
export function CreditsCard({ billing }: { billing: Billing }) {
  const { params, can } = useOrg();
  const credits = billing.credits;
  const plan = billing.plans.find((candidate) => candidate.key === billing.subscription?.plan);
  const topup = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/internal/org/billing/topup", { params })),
    onSuccess: ({ url }) => {
      globalThis.location.assign(url);
    },
  });
  const used = Math.min(credits.used_pages, credits.included_pages);
  const share = credits.included_pages > 0 ? (used / credits.included_pages) * 100 : 0;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Page credits</CardTitle>
        <CardDescription>
          Credit period {formatPeriod(credits.period_start, credits.period_end)} (UTC)
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="flex flex-wrap items-end gap-x-6 gap-y-2">
          <div>
            <p className="text-3xl font-semibold tabular-nums" aria-label="Pages left">
              {formatCount(credits.balance)}
            </p>
            <p className="text-sm text-muted-foreground">pages left</p>
          </div>
          <div className="min-w-48 flex-1">
            <p className="text-sm">
              {formatCount(credits.used_pages)} of {formatCount(credits.included_pages)} included
              pages used this period
            </p>
            <div
              className="mt-1.5 h-2 overflow-hidden rounded-full bg-muted"
              role="progressbar"
              aria-label="Included pages used"
              aria-valuemin={0}
              aria-valuemax={credits.included_pages}
              aria-valuenow={used}
            >
              <div className="h-full bg-primary" style={{ width: `${share}%` }} />
            </div>
          </div>
        </div>
        {credits.lots.length > 0 && (
          <ul className="flex flex-col gap-1 text-sm" aria-label="Credits">
            {credits.lots.map((lot) => (
              <li
                key={`${lot.kind}-${lot.created_at}`}
                className="flex flex-wrap justify-between gap-2"
              >
                <span>
                  {LOT_LABELS[lot.kind] ?? lot.kind}
                  {lot.note && lot.note !== LOT_LABELS[lot.kind] ? ` · ${lot.note}` : ""}
                </span>
                <span className="text-muted-foreground tabular-nums">
                  {formatCount(lot.remaining)} of {formatCount(lot.pages)} left ·{" "}
                  {lot.expires_at ? `expires ${formatDate(lot.expires_at)}` : "never expires"}
                </span>
              </li>
            ))}
          </ul>
        )}
        {plan?.topup_pages != null && plan.topup_price_usd != null && can("billing:manage") && (
          <div className="flex flex-col gap-2">
            <Button
              className="self-start"
              variant="outline"
              disabled={topup.isPending || billing.subscription?.status !== "active"}
              onClick={() => {
                topup.mutate();
              }}
            >
              Buy {formatCount(plan.topup_pages)} pages for {formatUsd(plan.topup_price_usd)}
            </Button>
            <p className="text-xs text-muted-foreground">Top-up pages are valid for 12 months.</p>
            <ErrorNotice error={topup.error} />
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/** Every credit entry, newest first. */
export function LedgerCard() {
  const { slug, params } = useOrg();
  const ledger = useInfiniteQuery({
    queryKey: ["credit-ledger", slug],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/internal/org/billing/ledger", {
          params: { ...params, query: { cursor: pageParam ?? undefined, limit: 50 } },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
  });
  const rows = ledger.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Credit history</CardTitle>
        <CardDescription>
          Pages are reserved at upload, charged when processing finishes and released when it fails.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {ledger.isError && <FormError message={errorMessage(ledger.error)} />}
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>When</TableHead>
                <TableHead>Entry</TableHead>
                <TableHead className="text-right">Pages</TableHead>
                <TableHead>For</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.id}>
                  <TableCell className="whitespace-nowrap">
                    {formatDateTime(row.created_at)}
                  </TableCell>
                  <TableCell>{ENTRY_LABELS[row.type] ?? row.type}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {row.pages > 0
                      ? `+${formatCount(row.pages)}`
                      : row.pages < 0
                        ? formatCount(row.pages)
                        : "—"}
                  </TableCell>
                  <TableCell className="text-sm text-muted-foreground">
                    {row.document_id ? (
                      <Link
                        to="/o/$slug/documents/$documentId"
                        params={{ slug, documentId: row.document_id }}
                        className="underline underline-offset-4"
                      >
                        {row.template_test_id ? "Template test" : `Document, run ${row.run ?? 1}`}
                      </Link>
                    ) : (
                      (row.note ?? row.reference ?? "")
                    )}
                  </TableCell>
                </TableRow>
              ))}
              {rows.length === 0 && !ledger.isPending && (
                <TableRow>
                  <TableCell colSpan={4} className="text-center text-muted-foreground">
                    No credit entries yet.
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </div>
        {ledger.hasNextPage && (
          <Button
            variant="outline"
            className="self-start"
            disabled={ledger.isFetchingNextPage}
            onClick={() => {
              void ledger.fetchNextPage();
            }}
          >
            Load more
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
