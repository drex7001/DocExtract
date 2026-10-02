import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";

import { api, orgHeader, type Storage, unwrap } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { ErrorNotice, PlanNotice } from "@/components/billing/error-notice";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { formText } from "@/lib/forms";

type Backend = "s3" | "gs" | "az";

const FIELDS: Record<
  Backend,
  { name: string; label: string; secret?: boolean; textarea?: boolean }[]
> = {
  s3: [
    { name: "region", label: "Region (e.g. eu-west-1, auto for R2)" },
    { name: "endpoint", label: "Endpoint (S3-compatible services; empty for AWS)" },
    { name: "access_key_id", label: "Access key ID" },
    { name: "secret_access_key", label: "Secret access key", secret: true },
  ],
  gs: [
    {
      name: "service_account_key",
      label: "Service account key (JSON)",
      secret: true,
      textarea: true,
    },
  ],
  az: [
    { name: "account_name", label: "Storage account name" },
    { name: "account_key", label: "Account key", secret: true },
    { name: "sas_key", label: "…or a SAS token", secret: true },
  ],
};

function backendOf(url: string | null): Backend {
  if (url?.startsWith("gs://")) {
    return "gs";
  }
  if (url?.startsWith("az://")) {
    return "az";
  }
  return "s3";
}

/** Settings → Storage: the organization's own bucket for new documents (§8.3, `byo_storage`). */
export function StorageCard() {
  const { slug, can } = useOrg();
  const queryClient = useQueryClient();
  const storage = useQuery({
    queryKey: ["storage", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/storage", { params: orgHeader(slug) })),
  });
  const data = storage.data;
  const [backend, setBackend] = useState<Backend | null>(null);
  const [removing, setRemoving] = useState(false);
  const chosen = backend ?? backendOf(data?.url ?? null);
  const editable = can("security:manage") && (data?.available ?? false);

  function body(form: FormData) {
    const options: Record<string, string | boolean> = {};
    for (const field of FIELDS[chosen]) {
      const value = formText(form, field.name);
      if (value) {
        options[field.name] = value;
      }
    }
    if (form.get("allow_http") === "on") {
      options.allow_http = true;
    }
    return { url: formText(form, "url"), options };
  }
  const check = useMutation({
    mutationFn: async (form: FormData) =>
      unwrap(
        await api.POST("/api/internal/org/storage/check", {
          params: orgHeader(slug),
          body: body(form),
        }),
      ),
  });
  const save = useMutation({
    mutationFn: async (form: FormData) =>
      unwrap(
        await api.PUT("/api/internal/org/storage", { params: orgHeader(slug), body: body(form) }),
      ),
    onSuccess: (saved: Storage) => {
      queryClient.setQueryData(["storage", slug], saved);
    },
  });
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE("/api/internal/org/storage", { params: orgHeader(slug) })),
    onSuccess: async () => {
      setRemoving(false);
      await queryClient.invalidateQueries({ queryKey: ["storage", slug] });
    },
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    check.reset();
    save.mutate(new FormData(event.currentTarget));
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Storage</CardTitle>
        <CardDescription>
          Keep uploaded files and page images in your own bucket. New documents go there; existing
          ones stay where they were stored.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {storage.isError && <FormError message={errorMessage(storage.error)} />}
        {data && !data.available && (
          <PlanNotice>Your own storage bucket comes with the Scale plan and up.</PlanNotice>
        )}
        {data && (
          <p className="text-sm">
            {data.byo ? (
              <>
                New documents go to <code>{data.url}</code>
                {data.verified_at && (
                  <span className="text-muted-foreground">
                    {" "}
                    (checked {formatDateTime(data.verified_at)})
                  </span>
                )}
                .
              </>
            ) : (
              "New documents go to the platform's storage."
            )}
            {data.documents_in_other_locations > 0 && (
              <span className="block text-xs text-muted-foreground">
                {data.documents_in_other_locations} document(s) are kept where they were stored
                before; they stay readable.
              </span>
            )}
          </p>
        )}
        {data && editable && (
          <form
            key={JSON.stringify(data)}
            className="flex max-w-xl flex-col gap-4"
            onSubmit={onSubmit}
            noValidate
          >
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="storage-backend">Provider</Label>
              <NativeSelect
                id="storage-backend"
                value={chosen}
                onChange={(event) => {
                  setBackend(event.target.value as Backend);
                }}
              >
                <option value="s3">Amazon S3 or S3-compatible (R2, B2, Wasabi, MinIO…)</option>
                <option value="gs">Google Cloud Storage</option>
                <option value="az">Azure Blob Storage</option>
              </NativeSelect>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="url">Bucket URL</Label>
              <Input
                id="url"
                name="url"
                defaultValue={data.url ?? ""}
                placeholder={`${chosen}://my-bucket/docextract`}
                required
              />
            </div>
            {FIELDS[chosen].map((field) => {
              const stored = data.options[field.name];
              return (
                <div key={field.name} className="flex flex-col gap-1.5">
                  <Label htmlFor={`storage-${field.name}`}>{field.label}</Label>
                  {field.textarea ? (
                    <Textarea
                      id={`storage-${field.name}`}
                      name={field.name}
                      rows={4}
                      defaultValue={stored ?? ""}
                    />
                  ) : (
                    <Input
                      id={`storage-${field.name}`}
                      name={field.name}
                      type={field.secret ? "password" : "text"}
                      defaultValue={stored ?? ""}
                      autoComplete="off"
                    />
                  )}
                </div>
              );
            })}
            {data.deployment_mode === "selfhost" && chosen === "s3" && (
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  name="allow_http"
                  defaultChecked={data.options.allow_http === "true"}
                />
                Allow plain http:// (a storage server on your network)
              </label>
            )}
            {check.data && (
              <p
                className={check.data.ok ? "text-sm text-emerald-600" : "text-sm text-destructive"}
              >
                {check.data.message}
              </p>
            )}
            <ErrorNotice error={save.error ?? check.error} />
            {save.isSuccess && <Notice>Saved. New documents go to this bucket.</Notice>}
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={save.isPending}>
                {save.isPending ? "Checking…" : "Check and save"}
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={check.isPending}
                onClick={(event) => {
                  const form = event.currentTarget.form;
                  if (form) {
                    check.mutate(new FormData(form));
                  }
                }}
              >
                Test connection
              </Button>
              {data.byo && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => {
                    setRemoving(true);
                  }}
                >
                  Use platform storage
                </Button>
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              Saving writes, reads back and deletes a test object. Credentials are stored encrypted
              and never shown again.
            </p>
          </form>
        )}
      </CardContent>
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title="Use platform storage"
        description="New documents go to the platform's storage again. Documents in your bucket stay there and stay readable while the bucket is reachable."
        confirmLabel="Switch"
        pending={remove.isPending}
        error={remove.error ? errorMessage(remove.error) : null}
        onConfirm={() => {
          remove.mutate();
        }}
      />
    </Card>
  );
}
