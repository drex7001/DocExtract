import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { type SubmitEvent } from "react";

import { api, orgHeader, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { PlanNotice } from "@/components/billing/error-notice";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useMeta } from "@/hooks/use-meta";
import { useOrg } from "@/hooks/use-org";
import { attachmentName, saveBlob } from "@/lib/download";
import { editionProvides, enterpriseAllows } from "@/lib/edition";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { formText } from "@/lib/forms";

function isoDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}

/** Download the audit log of a date range (ee/, `audit_export`). */
function AuditExport() {
  const { org, slug } = useOrg();
  const meta = useMeta();
  const exportFile = useMutation({
    mutationFn: async ({
      from,
      to,
      format,
    }: {
      from: string;
      to: string;
      format: "csv" | "jsonl";
    }) => {
      const result = await api.GET("/api/internal/org/audit-log/export", {
        params: { ...orgHeader(slug), query: { from, to, format } },
        parseAs: "blob",
      });
      const blob = unwrap(result);
      saveBlob(
        blob,
        attachmentName(result.response.headers.get("Content-Disposition"), `audit-log.${format}`),
      );
    },
  });
  if (!editionProvides(meta.data, "audit_export")) {
    return null;
  }
  if (!enterpriseAllows(meta.data, org, "audit_export")) {
    return <PlanNotice>Audit log export comes with the Enterprise plan.</PlanNotice>;
  }
  const today = new Date();
  const monthAgo = new Date(today.getTime() - 30 * 24 * 3600 * 1000);

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    exportFile.mutate({
      from: formText(form, "audit-from"),
      to: formText(form, "audit-to"),
      format: formText(form, "audit-format") === "jsonl" ? "jsonl" : "csv",
    });
  }

  return (
    <form className="flex flex-wrap items-end gap-3" onSubmit={onSubmit} noValidate>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="audit-from">From</Label>
        <Input id="audit-from" name="audit-from" type="date" defaultValue={isoDay(monthAgo)} />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="audit-to">To</Label>
        <Input id="audit-to" name="audit-to" type="date" defaultValue={isoDay(today)} />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="audit-format">Format</Label>
        <NativeSelect id="audit-format" name="audit-format" defaultValue="csv">
          <option value="csv">CSV</option>
          <option value="jsonl">JSON Lines</option>
        </NativeSelect>
      </div>
      <Button type="submit" variant="outline" disabled={exportFile.isPending}>
        <Download aria-hidden />
        Export
      </Button>
      <FormError message={exportFile.isError ? errorMessage(exportFile.error) : null} />
    </form>
  );
}

/** Security-relevant actions in the organization, newest first (`audit:read`). */
export function AuditLogCard() {
  const { slug } = useOrg();
  const log = useInfiniteQuery({
    queryKey: ["audit-log", slug],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/internal/org/audit-log", {
          params: { ...orgHeader(slug), query: { cursor: pageParam ?? undefined, limit: 50 } },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
  });
  const rows = log.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Audit log</CardTitle>
        <CardDescription>
          Who changed what: members, keys, webhooks, settings, approvals.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <AuditExport />
        {log.isError && <FormError message={errorMessage(log.error)} />}
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>When</TableHead>
                <TableHead>Action</TableHead>
                <TableHead>Actor</TableHead>
                <TableHead>Subject</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.id}>
                  <TableCell className="whitespace-nowrap">
                    {formatDateTime(row.created_at)}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{row.action}</TableCell>
                  <TableCell className="text-xs">
                    {row.actor.user_email ?? row.actor.api_key_id ?? row.actor.user_id ?? "—"}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{row.subject ?? "—"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
        {log.hasNextPage && (
          <Button
            variant="outline"
            className="self-center"
            disabled={log.isFetchingNextPage}
            onClick={() => {
              void log.fetchNextPage();
            }}
          >
            Load more
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
