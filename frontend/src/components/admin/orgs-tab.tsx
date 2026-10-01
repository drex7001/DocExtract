import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";

import { api, unwrap } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { errorMessage } from "@/lib/errors";
import { formatCount, formatDate, formatDateTime } from "@/lib/format";

/** Organizations: search by name, slug or id; open one for its tools. */
export function OrgsTab() {
  const [q, setQ] = useState("");
  const orgs = useQuery({
    queryKey: ["admin", "orgs", q],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/admin/orgs", { params: { query: { q: q || undefined } } }),
      ),
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Organizations</CardTitle>
        <CardDescription>Newest first.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <Input
          type="search"
          aria-label="Search organizations"
          placeholder="Name, slug or org_…"
          value={q}
          onChange={(event) => {
            setQ(event.target.value);
          }}
          className="max-w-sm"
        />
        {orgs.isError && <FormError message={errorMessage(orgs.error)} />}
        <Table aria-label="Organizations">
          <TableHeader>
            <TableRow>
              <TableHead>Organization</TableHead>
              <TableHead>Plan</TableHead>
              <TableHead className="text-right">Members</TableHead>
              <TableHead className="text-right">Pages, 30 days</TableHead>
              <TableHead>Created</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {(orgs.data ?? []).map((org) => (
              <TableRow key={org.id}>
                <TableCell>
                  <Link
                    to="/admin/orgs/$orgId"
                    params={{ orgId: org.id }}
                    className="underline underline-offset-4"
                  >
                    {org.name}
                  </Link>{" "}
                  <span className="text-xs text-muted-foreground">/o/{org.slug}</span>
                </TableCell>
                <TableCell className="capitalize">{org.plan}</TableCell>
                <TableCell className="text-right tabular-nums">{org.members}</TableCell>
                <TableCell className="text-right tabular-nums">
                  {formatCount(org.pages_30d)}
                </TableCell>
                <TableCell>{formatDate(org.created_at)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

/** Every operator action, newest first (also in each organization's own audit log, D-039). */
export function OperatorLogTab() {
  const log = useInfiniteQuery({
    queryKey: ["admin", "log"],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/internal/admin/log", {
          params: { query: { cursor: pageParam ?? undefined, limit: 50 } },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
  });
  const rows = log.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Operator log</CardTitle>
        <CardDescription>
          Impersonations, credit adjustments, plan changes, re-queues and kill-switches.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {log.isError && <FormError message={errorMessage(log.error)} />}
        <Table aria-label="Operator log">
          <TableHeader>
            <TableRow>
              <TableHead>When</TableHead>
              <TableHead>Action</TableHead>
              <TableHead>Organization</TableHead>
              <TableHead>Operator</TableHead>
              <TableHead>Details</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((row) => (
              <TableRow key={row.id}>
                <TableCell className="whitespace-nowrap">
                  {formatDateTime(row.created_at)}
                </TableCell>
                <TableCell className="font-mono text-xs">
                  {row.action.replace("operator.", "")}
                </TableCell>
                <TableCell>{row.organization ?? "—"}</TableCell>
                <TableCell>{row.operator ?? "—"}</TableCell>
                <TableCell
                  className="max-w-96 truncate font-mono text-xs"
                  title={JSON.stringify(row.meta)}
                >
                  {JSON.stringify(row.meta)}
                </TableCell>
              </TableRow>
            ))}
            {rows.length === 0 && !log.isPending && (
              <TableRow>
                <TableCell colSpan={5} className="text-center text-muted-foreground">
                  No operator actions yet.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
        {log.hasNextPage && (
          <Button
            variant="outline"
            className="self-start"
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
