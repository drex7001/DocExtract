import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { Copy, Plus } from "lucide-react";
import { type SubmitEvent, useState } from "react";

import { api, orgHeader, unwrap, type WebhookDelivery, type WebhookEndpoint } from "@/api/client";
import { Field, FormError, Notice } from "@/components/auth-page";
import { ErrorNotice, PlanNotice } from "@/components/billing/error-notice";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useOrg } from "@/hooks/use-org";
import { copyText } from "@/lib/clipboard";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { formText } from "@/lib/forms";
import { planAllows } from "@/lib/plan";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/_authed/o/$slug/webhooks")({
  component: WebhooksPage,
});

const EVENTS = [
  "extraction.completed",
  "extraction.needs_review",
  "extraction.failed",
  "extraction.approved",
] as const;
type Event = (typeof EVENTS)[number];
const DELIVERY_STATUSES = ["pending", "succeeded", "failed", "cancelled"] as const;

function endpointsKey(slug: string) {
  return ["webhooks", slug] as const;
}

function SecretBox({ secret }: { secret: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex flex-col gap-2">
      <code
        aria-label="Signing secret"
        className="rounded-md border bg-muted/40 p-3 font-mono text-sm break-all"
      >
        {secret}
      </code>
      <Button
        variant="outline"
        size="sm"
        className="self-start"
        onClick={() => {
          void copyText(secret).then(setCopied);
        }}
      >
        <Copy aria-hidden />
        {copied ? "Copied" : "Copy"}
      </Button>
    </div>
  );
}

function EventCheckboxes({ selected }: { selected: readonly string[] }) {
  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="mb-1 text-sm font-medium">Events</legend>
      {EVENTS.map((event) => (
        <label key={event} className="flex items-center gap-2 text-sm">
          <input type="checkbox" name={event} defaultChecked={selected.includes(event)} />
          <code>{event}</code>
        </label>
      ))}
    </fieldset>
  );
}

function chosenEvents(form: FormData): Event[] {
  return EVENTS.filter((event) => form.get(event) === "on");
}

/** Create or edit an endpoint; a new endpoint's secret is shown in the same dialog. */
function EndpointDialog({
  endpoint,
  open,
  onOpenChange,
}: {
  endpoint: WebhookEndpoint | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { slug } = useOrg();
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: async (form: FormData) => {
      const body = {
        url: formText(form, "url").trim(),
        description: formText(form, "description").trim() || null,
        events: chosenEvents(form),
      };
      if (endpoint) {
        const updated = unwrap(
          await api.PATCH("/api/internal/org/webhooks/{endpoint_id}", {
            params: { ...orgHeader(slug), path: { endpoint_id: endpoint.id } },
            body,
          }),
        );
        return { ...updated, secret: null };
      }
      return unwrap(
        await api.POST("/api/internal/org/webhooks", { params: orgHeader(slug), body }),
      );
    },
    onSuccess: async (result) => {
      await queryClient.invalidateQueries({ queryKey: endpointsKey(slug) });
      if (!result.secret) {
        onOpenChange(false);
      }
    },
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate(new FormData(event.currentTarget));
  }

  const secret = save.data?.secret;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) {
          save.reset();
        }
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            {secret ? "Endpoint created" : endpoint ? "Edit endpoint" : "Add an endpoint"}
          </DialogTitle>
          <DialogDescription>
            {secret
              ? "Verify every delivery with this secret (X-DocExtract-Signature). You can reveal it again later."
              : "Events are POSTed as signed JSON; any 2xx answer is a success. Failed deliveries are retried for about 8 hours."}
          </DialogDescription>
        </DialogHeader>
        {secret ? (
          <>
            <SecretBox secret={secret} />
            <DialogFooter>
              <Button
                onClick={() => {
                  onOpenChange(false);
                  save.reset();
                }}
              >
                Done
              </Button>
            </DialogFooter>
          </>
        ) : (
          <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
            <Field
              id="url"
              label="URL"
              type="url"
              placeholder="https://erp.example.com/hooks/docextract"
              defaultValue={endpoint?.url}
              required
            />
            <Field
              id="description"
              label="Description (optional)"
              defaultValue={endpoint?.description ?? ""}
            />
            <EventCheckboxes selected={endpoint?.events ?? EVENTS} />
            <ErrorNotice error={save.error} />
            <DialogFooter>
              <Button type="submit" disabled={save.isPending}>
                {endpoint ? "Save" : "Add endpoint"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function EndpointCard({ endpoint }: { endpoint: WebhookEndpoint }) {
  const { slug } = useOrg();
  const queryClient = useQueryClient();
  const params = { ...orgHeader(slug), path: { endpoint_id: endpoint.id } };
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState<"rotate" | "delete" | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: endpointsKey(slug) });

  const update = useMutation({
    mutationFn: async (body: { enabled?: boolean; is_default?: boolean }) =>
      unwrap(await api.PATCH("/api/internal/org/webhooks/{endpoint_id}", { params, body })),
    onSuccess: refresh,
  });
  const reveal = useMutation({
    mutationFn: async () =>
      unwrap(await api.GET("/api/internal/org/webhooks/{endpoint_id}/secret", { params })),
    onSuccess: (result) => {
      setSecret(result.secret);
    },
  });
  const rotate = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST("/api/internal/org/webhooks/{endpoint_id}/rotate-secret", { params })),
    onSuccess: async (result) => {
      setConfirm(null);
      setSecret(result.secret);
      await refresh();
    },
  });
  const test = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST("/api/internal/org/webhooks/{endpoint_id}/test", { params })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["webhook-deliveries", slug] }),
  });
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE("/api/internal/org/webhooks/{endpoint_id}", { params })),
    onSuccess: async () => {
      setConfirm(null);
      await refresh();
    },
  });
  const error = update.error ?? reveal.error ?? test.error;

  return (
    <Card className="gap-3 py-4">
      <CardHeader className="px-4">
        <CardTitle className="flex flex-wrap items-center gap-2 font-mono text-sm break-all">
          {endpoint.url}
          {endpoint.is_default && <Badge>Default</Badge>}
          {!endpoint.enabled && (
            <Badge variant="outline" className="text-destructive">
              Disabled
              {endpoint.disabled_reason === "consecutive_failures" && " after repeated failures"}
            </Badge>
          )}
        </CardTitle>
        <CardDescription>
          {endpoint.description && <span className="block">{endpoint.description}</span>}
          {endpoint.events.join(", ")}
          {endpoint.consecutive_failures > 0 &&
            ` · ${endpoint.consecutive_failures} failed deliveries in a row (50 disable it)`}
          {endpoint.previous_secret_expires_at &&
            ` · the previous secret also signs until ${formatDateTime(endpoint.previous_secret_expires_at)}`}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 px-4">
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={test.isPending}
            onClick={() => {
              test.mutate();
            }}
          >
            Send test event
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              reveal.mutate();
            }}
          >
            Reveal secret
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              rotate.reset();
              setConfirm("rotate");
            }}
          >
            Rotate secret
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              update.mutate({ enabled: !endpoint.enabled });
            }}
          >
            {endpoint.enabled ? "Disable" : "Enable"}
          </Button>
          {!endpoint.is_default && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                update.mutate({ is_default: true });
              }}
            >
              Make default
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setEditing(true);
            }}
          >
            Edit
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="text-destructive"
            onClick={() => {
              remove.reset();
              setConfirm("delete");
            }}
          >
            Delete
          </Button>
        </div>
        {test.isSuccess && <Notice>Test event queued — see the delivery log.</Notice>}
        <FormError message={error ? errorMessage(error) : null} />
        {secret && (
          <div className="flex flex-col gap-1">
            <p className="text-xs text-muted-foreground">
              Signing secret (revealing it is recorded in the audit log):
            </p>
            <SecretBox secret={secret} />
          </div>
        )}
      </CardContent>
      <EndpointDialog endpoint={endpoint} open={editing} onOpenChange={setEditing} />
      <ConfirmDialog
        open={confirm === "rotate"}
        onOpenChange={(open) => {
          setConfirm(open ? "rotate" : null);
        }}
        title="Rotate signing secret"
        description="A new secret signs every delivery from now on; the current one keeps signing too for 24 hours, so receivers can switch over."
        confirmLabel="Rotate"
        pending={rotate.isPending}
        error={rotate.error ? errorMessage(rotate.error) : null}
        onConfirm={() => {
          rotate.mutate();
        }}
      />
      <ConfirmDialog
        open={confirm === "delete"}
        onOpenChange={(open) => {
          setConfirm(open ? "delete" : null);
        }}
        title="Delete endpoint"
        description="Pending deliveries to this endpoint are cancelled. The delivery log keeps its entries."
        confirmLabel="Delete"
        destructive
        pending={remove.isPending}
        error={remove.error ? errorMessage(remove.error) : null}
        onConfirm={() => {
          remove.mutate();
        }}
      />
    </Card>
  );
}

const deliveryStyles: Record<WebhookDelivery["status"], string> = {
  pending: "bg-muted text-muted-foreground",
  succeeded: "bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200",
  failed: "bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200",
  cancelled: "bg-muted text-muted-foreground",
};

function DeliveryDetail({ id, onClose }: { id: string; onClose: () => void }) {
  const { slug } = useOrg();
  const queryClient = useQueryClient();
  const params = { ...orgHeader(slug), path: { delivery_id: id } };
  const detail = useQuery({
    queryKey: ["webhook-delivery", slug, id],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/webhooks/deliveries/{delivery_id}", { params })),
  });
  const resend = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/internal/org/webhooks/deliveries/{delivery_id}/resend", { params }),
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["webhook-deliveries", slug] }),
  });
  const data = detail.data;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) {
          onClose();
        }
      }}
    >
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Delivery {id}</DialogTitle>
          <DialogDescription>
            {data
              ? `${data.event} · ${data.status} · ${data.attempts} ${data.attempts === 1 ? "attempt" : "attempts"} to ${data.url}`
              : "Loading…"}
          </DialogDescription>
        </DialogHeader>
        {detail.isError && <FormError message={errorMessage(detail.error)} />}
        {data && (
          <div className="flex flex-col gap-3 text-sm">
            {data.last_error && <FormError message={data.last_error} />}
            <div>
              <p className="mb-1 font-medium">Payload</p>
              <pre className="max-h-64 overflow-auto rounded-md bg-muted/40 p-3 text-xs">
                {JSON.stringify(data.payload, null, 2)}
              </pre>
            </div>
            <div>
              <p className="mb-1 font-medium">
                Response{data.last_status_code ? ` (HTTP ${data.last_status_code})` : ""}
                {data.response_ms !== null && ` in ${data.response_ms} ms`}
              </p>
              <pre className="max-h-40 overflow-auto rounded-md bg-muted/40 p-3 text-xs whitespace-pre-wrap">
                {data.response_snippet ?? "—"}
              </pre>
            </div>
          </div>
        )}
        {resend.isSuccess && <Notice>Sent again as a new delivery with the same event id.</Notice>}
        <FormError message={resend.error ? errorMessage(resend.error) : null} />
        <DialogFooter>
          <Button
            variant="outline"
            disabled={resend.isPending || !data}
            onClick={() => {
              resend.mutate();
            }}
          >
            Resend
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function DeliveryLog({ endpoints }: { endpoints: WebhookEndpoint[] }) {
  const { slug } = useOrg();
  const [endpoint, setEndpoint] = useState("");
  const [status, setStatus] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const deliveries = useInfiniteQuery({
    queryKey: ["webhook-deliveries", slug, endpoint, status],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/internal/org/webhooks/deliveries", {
          params: {
            ...orgHeader(slug),
            query: {
              endpoint: endpoint || undefined,
              status: DELIVERY_STATUSES.find((value) => value === status),
              cursor: pageParam ?? undefined,
            },
          },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    refetchInterval: 15 * 1000,
  });
  const rows = deliveries.data?.pages.flatMap((page) => page.data) ?? [];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap gap-3">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="delivery-endpoint">Endpoint</Label>
          <NativeSelect
            id="delivery-endpoint"
            value={endpoint}
            onChange={(event) => {
              setEndpoint(event.target.value);
            }}
          >
            <option value="">All endpoints</option>
            {endpoints.map((item) => (
              <option key={item.id} value={item.id}>
                {item.url}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="delivery-status">Status</Label>
          <NativeSelect
            id="delivery-status"
            value={status}
            onChange={(event) => {
              setStatus(event.target.value);
            }}
          >
            <option value="">Any status</option>
            {DELIVERY_STATUSES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </NativeSelect>
        </div>
      </div>
      {deliveries.isError && <FormError message={errorMessage(deliveries.error)} />}
      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Event</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>To</TableHead>
              <TableHead className="text-right">Attempts</TableHead>
              <TableHead>Last answer</TableHead>
              <TableHead>Created</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((row) => (
              <TableRow key={row.id}>
                <TableCell>
                  <button
                    type="button"
                    className="font-mono text-xs underline underline-offset-4"
                    onClick={() => {
                      setOpen(row.id);
                    }}
                  >
                    {row.event}
                  </button>
                  {row.extraction_id && (
                    <span className="block font-mono text-xs text-muted-foreground">
                      {row.extraction_id}
                    </span>
                  )}
                </TableCell>
                <TableCell>
                  <span
                    className={cn(
                      "rounded-md px-2 py-0.5 text-xs font-medium",
                      deliveryStyles[row.status],
                    )}
                  >
                    {row.status}
                  </span>
                  {row.next_attempt_at && row.status === "pending" && (
                    <span className="block text-xs text-muted-foreground">
                      next {formatDateTime(row.next_attempt_at)}
                    </span>
                  )}
                </TableCell>
                <TableCell className="max-w-64 truncate font-mono text-xs" title={row.url}>
                  {row.url}
                </TableCell>
                <TableCell className="text-right tabular-nums">{row.attempts}</TableCell>
                <TableCell className="text-xs">
                  {row.last_status_code ? `HTTP ${row.last_status_code}` : (row.last_error ?? "—")}
                </TableCell>
                <TableCell className="whitespace-nowrap">
                  {formatDateTime(row.created_at)}
                </TableCell>
              </TableRow>
            ))}
            {deliveries.isSuccess && rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={6} className="py-8 text-center text-muted-foreground">
                  No deliveries yet. They are kept for 30 days.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </div>
      {deliveries.hasNextPage && (
        <Button
          variant="outline"
          className="self-center"
          disabled={deliveries.isFetchingNextPage}
          onClick={() => {
            void deliveries.fetchNextPage();
          }}
        >
          Load more
        </Button>
      )}
      {open && (
        <DeliveryDetail
          id={open}
          onClose={() => {
            setOpen(null);
          }}
        />
      )}
    </div>
  );
}

/** Webhooks (Appendix D): endpoints, secrets, test events, the delivery log with resend. */
function WebhooksPage() {
  const { org, slug } = useOrg();
  const allowed = planAllows(org, "webhooks");
  const [creating, setCreating] = useState(false);
  const endpoints = useQuery({
    queryKey: endpointsKey(slug),
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/webhooks", { params: orgHeader(slug) })),
  });
  const list = endpoints.data ?? [];

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Webhooks</h1>
          <p className="text-sm text-muted-foreground">
            Get notified when documents complete, need review, fail or are approved.
          </p>
        </div>
        <Button
          disabled={!allowed}
          onClick={() => {
            setCreating(true);
          }}
        >
          <Plus aria-hidden />
          Add endpoint
        </Button>
      </div>
      {!allowed && <PlanNotice>Webhooks come with paid plans.</PlanNotice>}
      <Tabs defaultValue="endpoints">
        <TabsList>
          <TabsTrigger value="endpoints">Endpoints</TabsTrigger>
          <TabsTrigger value="deliveries">Delivery log</TabsTrigger>
        </TabsList>
        <TabsContent value="endpoints" className="flex flex-col gap-3">
          {endpoints.isError && <FormError message={errorMessage(endpoints.error)} />}
          {endpoints.isSuccess && list.length === 0 && (
            <Notice>No endpoints yet. The first one becomes the default endpoint.</Notice>
          )}
          {list.map((endpoint) => (
            <EndpointCard key={endpoint.id} endpoint={endpoint} />
          ))}
        </TabsContent>
        <TabsContent value="deliveries">
          <DeliveryLog endpoints={list} />
        </TabsContent>
      </Tabs>
      <EndpointDialog endpoint={null} open={creating} onOpenChange={setCreating} />
    </div>
  );
}
