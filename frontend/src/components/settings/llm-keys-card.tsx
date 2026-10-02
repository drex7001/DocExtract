import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";

import { api, type LlmKeys, orgHeader, unwrap } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { ErrorNotice } from "@/components/billing/error-notice";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import { useMeta } from "@/hooks/use-meta";
import { useOrg } from "@/hooks/use-org";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { formText } from "@/lib/forms";

type Provider = LlmKeys["providers"][number];

const NAMES: Record<string, string> = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  gemini: "Google Gemini",
};

/** Settings → LLM keys: the organization's own provider keys (§10.3, M10). */
export function LlmKeysCard() {
  const { slug, can } = useOrg();
  const meta = useMeta();
  const queryClient = useQueryClient();
  const keys = useQuery({
    queryKey: ["llm-keys", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/llm-keys", { params: orgHeader(slug) })),
  });
  const [provider, setProvider] = useState<Provider | null>(null);
  const set = (data: LlmKeys) => {
    queryClient.setQueryData(["llm-keys", slug], data);
  };
  const save = useMutation({
    mutationFn: async (body: { provider: Provider; api_key: string; base_url: string | null }) =>
      unwrap(
        await api.PUT("/api/internal/org/llm-keys/{provider}", {
          params: { ...orgHeader(slug), path: { provider: body.provider } },
          body: { api_key: body.api_key, base_url: body.base_url },
        }),
      ),
    onSuccess: set,
  });
  const remove = useMutation({
    mutationFn: async (name: Provider) =>
      unwrap(
        await api.DELETE("/api/internal/org/llm-keys/{provider}", {
          params: { ...orgHeader(slug), path: { provider: name } },
        }),
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["llm-keys", slug] });
    },
  });
  const only = useMutation({
    mutationFn: async (keysOnly: boolean) =>
      unwrap(
        await api.PATCH("/api/internal/org/llm-keys", {
          params: orgHeader(slug),
          body: { keys_only: keysOnly },
        }),
      ),
    onSuccess: set,
  });
  const editable = can("security:manage");
  const data = keys.data;
  const chosen = provider ?? data?.providers[0] ?? "openai";

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    save.mutate(
      {
        provider: chosen,
        api_key: formText(form, "api_key"),
        base_url: formText(form, "base_url") || null,
      },
      {
        onSuccess: () => {
          formElement.reset();
        },
      },
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>LLM keys</CardTitle>
        <CardDescription>
          Process documents with your own OpenAI, Anthropic or Gemini account: the same models and
          routes, billed to you by the provider.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {keys.isError && <FormError message={errorMessage(keys.error)} />}
        {data && !data.available && (
          <p className="rounded-md border border-dashed px-3 py-2 text-sm text-muted-foreground">
            Saved keys are used once the BYO-LLM add-on is on
            {meta.data?.billing.enabled ? " (Billing)" : ""}.
          </p>
        )}
        {data && (
          <>
            <ul className="flex flex-col divide-y rounded-lg border">
              {data.keys.map((key) => (
                <li
                  key={key.provider}
                  className="flex flex-wrap items-center gap-3 px-3 py-2 text-sm"
                >
                  <span className="flex-1">
                    <span className="font-medium">{NAMES[key.provider] ?? key.provider}</span>{" "}
                    <code className="text-xs text-muted-foreground">…{key.key_hint}</code>
                    <span className="block text-xs text-muted-foreground">
                      {key.base_url ? `${key.base_url} · ` : ""}tested{" "}
                      {formatDateTime(key.verified_at)}
                    </span>
                  </span>
                  {editable && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        remove.mutate(key.provider);
                      }}
                    >
                      Remove
                    </Button>
                  )}
                </li>
              ))}
              {data.keys.length === 0 && (
                <li className="px-3 py-3 text-sm text-muted-foreground">
                  No keys: documents use the platform's providers.
                </li>
              )}
            </ul>
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={data.keys_only}
                disabled={!editable || data.keys_only_forced || !data.available || only.isPending}
                onChange={(event) => {
                  only.mutate(event.target.checked);
                }}
                className="mt-1"
              />
              <span>
                Use only our keys
                <span className="block text-xs text-muted-foreground">
                  {data.keys_only_forced
                    ? "On with the BYO-LLM add-on: documents never use the platform's keys."
                    : "Documents never go through the platform's provider accounts; a route none of your keys covers fails."}
                </span>
              </span>
            </label>
            {editable && data.providers.length > 0 && (
              <form className="flex flex-col gap-3" onSubmit={onSubmit} noValidate>
                <div className="flex flex-wrap items-end gap-3">
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor="llm-provider">Provider</Label>
                    <NativeSelect
                      id="llm-provider"
                      value={chosen}
                      onChange={(event) => {
                        setProvider(event.target.value as Provider);
                      }}
                    >
                      {data.providers.map((name) => (
                        <option key={name} value={name}>
                          {NAMES[name] ?? name}
                        </option>
                      ))}
                    </NativeSelect>
                  </div>
                  <div className="flex min-w-64 flex-1 flex-col gap-1.5">
                    <Label htmlFor="api_key">API key</Label>
                    <Input
                      id="api_key"
                      name="api_key"
                      type="password"
                      autoComplete="off"
                      required
                    />
                  </div>
                </div>
                {chosen === "openai" && (
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor="base_url">Base URL (optional: a compatible gateway)</Label>
                    <Input id="base_url" name="base_url" placeholder="https://api.openai.com/v1" />
                  </div>
                )}
                <ErrorNotice error={save.error ?? remove.error ?? only.error} />
                {save.isSuccess && <Notice>Key tested and saved.</Notice>}
                <Button type="submit" className="self-start" disabled={save.isPending}>
                  {save.isPending ? "Testing…" : "Test and save"}
                </Button>
              </form>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
