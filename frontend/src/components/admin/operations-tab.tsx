import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, type AdminOperations, unwrap } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
import { errorMessage } from "@/lib/errors";
import { formatCount, formatDateTime, formatRatio, formatUsdAmount } from "@/lib/format";

type Breaker = AdminOperations["breakers"][number];

function age(seconds: number | null | undefined): string {
  if (seconds == null) {
    return "—";
  }
  if (seconds < 120) {
    return `${seconds} s`;
  }
  return seconds < 7200 ? `${Math.round(seconds / 60)} min` : `${Math.round(seconds / 3600)} h`;
}

/** The kill-switch (§15.2): keep a model's breaker open (skipped in every route) until released. */
function KillSwitch({ breaker, onDone }: { breaker: Breaker; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const force = useMutation({
    mutationFn: async (forced: boolean) =>
      unwrap(
        await api.POST("/api/internal/admin/providers/force", {
          body: {
            provider: breaker.provider,
            model: breaker.model,
            open: forced,
            reason: reason || null,
          },
        }),
      ),
    onSuccess: () => {
      setOpen(false);
      onDone();
    },
  });
  if (breaker.forced_open) {
    return (
      <Button
        size="sm"
        variant="outline"
        disabled={force.isPending}
        onClick={() => {
          force.mutate(false);
        }}
      >
        Release
      </Button>
    );
  }
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        onClick={() => {
          force.reset();
          setOpen(true);
        }}
      >
        Force open
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={`Force ${breaker.provider} · ${breaker.model} open`}
        description="Every worker skips this model in every route (within 5 s) until you release it; documents fall back to the next entry, or wait for a provider."
        confirmLabel="Force open"
        destructive
        pending={force.isPending}
        error={force.error ? errorMessage(force.error) : null}
        onConfirm={() => {
          force.mutate(true);
        }}
      >
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="force-reason">Reason</Label>
          <Input
            id="force-reason"
            value={reason}
            maxLength={300}
            placeholder="Provider incident, wrong answers since 14:00…"
            onChange={(event) => {
              setReason(event.target.value);
            }}
          />
        </div>
      </ConfirmDialog>
    </>
  );
}

function Requeue({ codes }: { codes: string[] }) {
  const [code, setCode] = useState(codes[0] ?? "provider_unavailable");
  const requeue = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/internal/admin/requeue", {
          body: { failure_code: code, since_hours: 24, limit: 50 },
        }),
      ),
  });
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="requeue-code">Failure code</Label>
          <NativeSelect
            id="requeue-code"
            value={code}
            onChange={(event) => {
              setCode(event.target.value);
            }}
          >
            {[...new Set([...codes, "provider_unavailable", "extraction_failed"])].map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </NativeSelect>
        </div>
        <Button
          variant="outline"
          disabled={requeue.isPending}
          onClick={() => {
            requeue.mutate();
          }}
        >
          Re-queue (last 24 h, up to 50)
        </Button>
      </div>
      {requeue.data && (
        <Notice>
          Re-queued {requeue.data.requeued.length}; skipped {requeue.data.skipped.length}.
        </Notice>
      )}
      <FormError message={requeue.error ? errorMessage(requeue.error) : null} />
    </div>
  );
}

/** Operations (§15.2): queue, failures, breakers and the kill-switch, LLM calls, spend, webhooks. */
export function OperationsTab() {
  const queryClient = useQueryClient();
  const operations = useQuery({
    queryKey: ["admin", "operations"],
    queryFn: async () => unwrap(await api.GET("/api/internal/admin/operations")),
    refetchInterval: 15_000,
  });
  const data = operations.data;
  if (operations.isError) {
    return <FormError message={errorMessage(operations.error)} />;
  }
  if (!data) {
    return <p className="text-sm text-muted-foreground">Loading…</p>;
  }
  const webhooksDone = data.webhooks_24h.succeeded + data.webhooks_24h.failed;
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle>LLM spend today</CardTitle>
            <CardDescription>Against the previous 7 days' average.</CardDescription>
          </CardHeader>
          <CardContent className="flex items-center gap-3">
            <span className="text-2xl font-semibold tabular-nums">
              {formatUsdAmount(data.spend.today_usd)}
            </span>
            <span className="text-sm text-muted-foreground">
              avg {formatUsdAmount(data.spend.average_7d_usd)}
            </span>
            {data.spend.spike && <Badge>Spike</Badge>}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Jobs</CardTitle>
            <CardDescription>Finished per minute over the last 10 minutes.</CardDescription>
          </CardHeader>
          <CardContent className="text-2xl font-semibold tabular-nums">
            {data.jobs_per_min}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Webhooks, 24 h</CardTitle>
            <CardDescription>
              {data.webhooks_24h.succeeded} delivered · {data.webhooks_24h.failed} failed ·{" "}
              {data.webhooks_24h.pending} retrying
            </CardDescription>
          </CardHeader>
          <CardContent className="text-2xl font-semibold tabular-nums">
            {webhooksDone
              ? `${formatRatio(data.webhooks_24h.failed / webhooksDone)} failed`
              : "No deliveries"}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Queue</CardTitle>
        </CardHeader>
        <CardContent>
          <Table aria-label="Queue">
            <TableHeader>
              <TableRow>
                <TableHead>Queue</TableHead>
                <TableHead className="text-right">Ready</TableHead>
                <TableHead className="text-right">Scheduled</TableHead>
                <TableHead className="text-right">Running</TableHead>
                <TableHead className="text-right">Oldest waiting</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.queues.map((queue) => (
                <TableRow key={queue.queue}>
                  <TableCell>{queue.queue}</TableCell>
                  <TableCell className="text-right tabular-nums">{queue.ready}</TableCell>
                  <TableCell className="text-right tabular-nums">{queue.scheduled}</TableCell>
                  <TableCell className="text-right tabular-nums">{queue.running}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {age(queue.oldest_ready_s)}
                  </TableCell>
                </TableRow>
              ))}
              {data.queues.length === 0 && (
                <TableRow>
                  <TableCell colSpan={5} className="text-center text-muted-foreground">
                    The queue is empty.
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Providers</CardTitle>
          <CardDescription>
            Circuit breakers and the last hour of LLM calls · fallback rate (24 h){" "}
            {formatRatio(data.fallback_rate_24h)}
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <Table aria-label="LLM calls, last hour">
            <TableHeader>
              <TableRow>
                <TableHead>Provider · model</TableHead>
                <TableHead className="text-right">Calls</TableHead>
                <TableHead className="text-right">Errors</TableHead>
                <TableHead className="text-right">Fallbacks</TableHead>
                <TableHead className="text-right">p50</TableHead>
                <TableHead className="text-right">p95</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.llm_last_hour.map((row) => (
                <TableRow key={`${row.provider}-${row.model}`}>
                  <TableCell>
                    {row.provider} · {row.model}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {formatCount(row.calls)}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {row.errors} ({formatRatio(row.calls ? row.errors / row.calls : null)})
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{row.fallbacks}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {row.p50_ms == null ? "—" : `${row.p50_ms} ms`}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {row.p95_ms == null ? "—" : `${row.p95_ms} ms`}
                  </TableCell>
                </TableRow>
              ))}
              {data.llm_last_hour.length === 0 && (
                <TableRow>
                  <TableCell colSpan={6} className="text-center text-muted-foreground">
                    No LLM calls in the last hour.
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
          <Table aria-label="Circuit breakers">
            <TableHeader>
              <TableRow>
                <TableHead>Provider · model</TableHead>
                <TableHead>State</TableHead>
                <TableHead>Last error</TableHead>
                <TableHead>Updated</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.breakers.map((breaker) => (
                <TableRow key={`${breaker.provider}-${breaker.model}`}>
                  <TableCell>
                    {breaker.provider} · {breaker.model}
                  </TableCell>
                  <TableCell>
                    {breaker.forced_open ? (
                      <Badge title={breaker.forced_reason ?? undefined}>Forced open</Badge>
                    ) : (
                      <Badge variant="outline">{breaker.state.replace("_", "-")}</Badge>
                    )}
                  </TableCell>
                  <TableCell>{breaker.last_error_class ?? "—"}</TableCell>
                  <TableCell className="whitespace-nowrap">
                    {formatDateTime(breaker.updated_at)}
                  </TableCell>
                  <TableCell className="text-right">
                    <KillSwitch
                      breaker={breaker}
                      onDone={() => {
                        void queryClient.invalidateQueries({ queryKey: ["admin", "operations"] });
                      }}
                    />
                  </TableCell>
                </TableRow>
              ))}
              {data.breakers.length === 0 && (
                <TableRow>
                  <TableCell colSpan={5} className="text-center text-muted-foreground">
                    No breaker has opened or been forced yet.
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Failures, 24 h</CardTitle>
          <CardDescription>
            Failed documents by code. Re-queue them once the cause is fixed: each is processed again
            as a new run (charged like a re-run, released if it fails).
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {data.failures_24h.length === 0 ? (
            <p className="text-sm text-muted-foreground">No failures.</p>
          ) : (
            <ul className="flex flex-col gap-1 text-sm">
              {data.failures_24h.map((failure) => (
                <li key={failure.code} className="flex justify-between gap-2">
                  <code>{failure.code}</code>
                  <span className="tabular-nums">{failure.count}</span>
                </li>
              ))}
            </ul>
          )}
          <Requeue codes={data.failures_24h.map((failure) => failure.code)} />
        </CardContent>
      </Card>
    </div>
  );
}
