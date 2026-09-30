import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { Copy, Plus } from "lucide-react";
import { type SubmitEvent, useState } from "react";

import { api, type ApiKey, orgHeader, unwrap } from "@/api/client";
import { Field, FormError, Notice } from "@/components/auth-page";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useOrg } from "@/hooks/use-org";
import { copyText } from "@/lib/clipboard";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { formText } from "@/lib/forms";

export const Route = createFileRoute("/_authed/o/$slug/api-keys")({
  component: ApiKeysPage,
});

const SCOPES = [
  ["extractions:write", "Upload, approve and delete documents"],
  ["extractions:read", "Read documents, results and usage"],
  ["templates:read", "Read templates and their schemas"],
] as const;
type Scope = (typeof SCOPES)[number][0];

function CreateKeyDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { slug } = useOrg();
  const queryClient = useQueryClient();
  const [copied, setCopied] = useState(false);
  const create = useMutation({
    mutationFn: async (body: { name: string; mode: "live" | "test"; scopes: Scope[] }) =>
      unwrap(await api.POST("/api/internal/org/api-keys", { params: orgHeader(slug), body })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["api-keys", slug] }),
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    create.mutate({
      name: formText(form, "key-name"),
      mode: formText(form, "mode") === "test" ? "test" : "live",
      scopes: SCOPES.map(([scope]) => scope).filter((scope) => form.get(scope) === "on"),
    });
  }

  const created = create.data;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) {
          create.reset();
          setCopied(false);
        }
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{created ? "Copy your API key" : "Create an API key"}</DialogTitle>
          <DialogDescription>
            {created
              ? "This is the only time the full key is shown. Store it in your secret manager now."
              : "Keys belong to the organization. Test keys are processed normally, never billed and limited to 50 pages a day."}
          </DialogDescription>
        </DialogHeader>
        {created ? (
          <div className="flex flex-col gap-3">
            <code
              aria-label="New API key"
              className="rounded-md border bg-muted/40 p-3 font-mono text-sm break-all"
            >
              {created.key}
            </code>
            <Button
              variant="outline"
              className="self-start"
              onClick={() => {
                void copyText(created.key).then(setCopied);
              }}
            >
              <Copy aria-hidden />
              {copied ? "Copied" : "Copy"}
            </Button>
            <DialogFooter>
              <Button
                onClick={() => {
                  onOpenChange(false);
                  create.reset();
                  setCopied(false);
                }}
              >
                Done
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
            <Field
              id="key-name"
              label="Name"
              placeholder="ERP integration"
              required
              maxLength={100}
            />
            <fieldset className="flex flex-col gap-2">
              <legend className="mb-1 text-sm font-medium">Mode</legend>
              <label className="flex items-center gap-2 text-sm">
                <input type="radio" name="mode" value="live" defaultChecked /> Live
              </label>
              <label className="flex items-center gap-2 text-sm">
                <input type="radio" name="mode" value="test" /> Test
              </label>
            </fieldset>
            <fieldset className="flex flex-col gap-2">
              <legend className="mb-1 text-sm font-medium">Scopes</legend>
              {SCOPES.map(([scope, description]) => (
                <label key={scope} className="flex items-start gap-2 text-sm">
                  <input type="checkbox" name={scope} defaultChecked className="mt-1" />
                  <span>
                    <code>{scope}</code>
                    <span className="block text-xs text-muted-foreground">{description}</span>
                  </span>
                </label>
              ))}
            </fieldset>
            <FormError message={create.error ? errorMessage(create.error) : null} />
            <DialogFooter>
              <Button type="submit" disabled={create.isPending}>
                Create key
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** API keys (Appendix D): create → shown once, list with prefix and last use, revoke. */
function ApiKeysPage() {
  const { slug } = useOrg();
  const queryClient = useQueryClient();
  const keys = useQuery({
    queryKey: ["api-keys", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/api-keys", { params: orgHeader(slug) })),
  });
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const revoke = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/internal/org/api-keys/{key_id}", {
          params: { ...orgHeader(slug), path: { key_id: id } },
        }),
      ),
    onSuccess: async () => {
      setRevoking(null);
      await queryClient.invalidateQueries({ queryKey: ["api-keys", slug] });
    },
  });

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">API keys</h1>
          <p className="text-sm text-muted-foreground">
            Authenticate <code>/v1</code> requests with <code>Authorization: Bearer dx_live_…</code>
            .
          </p>
        </div>
        <Button
          onClick={() => {
            setCreating(true);
          }}
        >
          <Plus aria-hidden />
          Create key
        </Button>
      </div>
      {keys.isError && <FormError message={errorMessage(keys.error)} />}
      {keys.data?.length === 0 && <Notice>No API keys yet.</Notice>}
      {keys.data && keys.data.length > 0 && (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Key</TableHead>
                <TableHead>Scopes</TableHead>
                <TableHead>Created</TableHead>
                <TableHead>Last used</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {keys.data.map((key) => (
                <TableRow
                  key={key.id}
                  className={key.revoked_at ? "text-muted-foreground" : undefined}
                >
                  <TableCell className="font-medium">
                    {key.name}
                    {key.mode === "test" && (
                      <Badge variant="outline" className="ml-2">
                        test
                      </Badge>
                    )}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{key.prefix}…</TableCell>
                  <TableCell className="text-xs">{key.scopes.join(", ")}</TableCell>
                  <TableCell className="whitespace-nowrap">
                    {formatDateTime(key.created_at)}
                    {key.created_by && (
                      <span className="block text-xs text-muted-foreground">
                        by {key.created_by}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="whitespace-nowrap">
                    {key.last_used_at ? formatDateTime(key.last_used_at) : "Never"}
                  </TableCell>
                  <TableCell className="text-right">
                    {key.revoked_at ? (
                      <span className="text-xs">Revoked {formatDateTime(key.revoked_at)}</span>
                    ) : (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          revoke.reset();
                          setRevoking(key);
                        }}
                      >
                        Revoke
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <CreateKeyDialog open={creating} onOpenChange={setCreating} />
      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => {
          if (!open) {
            setRevoking(null);
          }
        }}
        title="Revoke API key"
        description={`Requests with “${revoking?.name ?? ""}” (${revoking?.prefix ?? ""}…) are refused from now on. This can't be undone.`}
        confirmLabel="Revoke"
        destructive
        pending={revoke.isPending}
        error={revoke.error ? errorMessage(revoke.error) : null}
        onConfirm={() => {
          if (revoking) {
            revoke.mutate(revoking.id);
          }
        }}
      />
    </div>
  );
}
