import { useInfiniteQuery } from "@tanstack/react-query";

import { api, orgHeader, unwrap } from "@/api/client";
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
import { formatDateTime } from "@/lib/format";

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
