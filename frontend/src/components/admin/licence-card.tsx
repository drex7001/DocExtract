import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent } from "react";

import { api, unwrap } from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useMeta } from "@/hooks/use-meta";
import { errorMessage } from "@/lib/errors";
import { formatDate } from "@/lib/format";
import { formText } from "@/lib/forms";

/** Edition and Enterprise licence: holder, seats, expiry and warnings (ee/; community instances say so). */
export function LicenceCard() {
  const meta = useMeta();
  const installed = meta.data?.plugins.includes("ee") ?? false;
  const licence = useQuery({
    queryKey: ["admin", "licence"],
    queryFn: async () => unwrap(await api.GET("/api/internal/admin/licence")),
    enabled: installed,
  });
  const data = licence.data;
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          Edition{" "}
          <Badge variant="outline" className="capitalize">
            {meta.data?.edition ?? "…"}
          </Badge>
        </CardTitle>
        <CardDescription>
          {data?.licensee
            ? `Enterprise licence for ${data.licensee}`
            : installed
              ? "No Enterprise licence (DOCEXTRACT_LICENSE_KEY)."
              : "Community build: the Enterprise plugins are not installed."}
        </CardDescription>
      </CardHeader>
      {data && (
        <CardContent className="flex flex-col gap-2 text-sm">
          {data.state !== "none" && (
            <p>
              {data.seats === null
                ? `${data.seats_used} seats used (unlimited)`
                : `${data.seats_used} of ${data.seats} seats used`}
              {data.expires_at ? ` · expires ${formatDate(data.expires_at)}` : " · perpetual"}
              {data.features.length > 0 ? ` · ${data.features.join(", ")}` : ""}
            </p>
          )}
          {data.warnings.map((warning) => (
            <FormError key={warning} message={warning} />
          ))}
        </CardContent>
      )}
      {licence.isError && (
        <CardContent>
          <FormError message={errorMessage(licence.error)} />
        </CardContent>
      )}
    </Card>
  );
}

/** Verify an email domain for an organization by hand (D-041: internal domains without public DNS). */
export function DomainToolCard({ orgId }: { orgId: string }) {
  const queryClient = useQueryClient();
  const key = ["admin", "domains", orgId];
  const domains = useQuery({
    queryKey: key,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/admin/orgs/{org_id}/domains", {
          params: { path: { org_id: orgId } },
        }),
      ),
  });
  const verify = useMutation({
    mutationFn: async (domain: string) =>
      unwrap(
        await api.POST("/api/internal/admin/orgs/{org_id}/domains", {
          params: { path: { org_id: orgId } },
          body: { domain },
        }),
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: key });
    },
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    verify.mutate(formText(new FormData(event.currentTarget), "admin-domain"));
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Verified domains</CardTitle>
        <CardDescription>
          Single sign-on and SCIM act only on these. Verify one by hand when it has no public DNS
          (audited in the organization's log).
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <ul className="text-sm">
          {(domains.data ?? []).map((domain) => (
            <li key={domain.id}>
              {domain.domain} —{" "}
              {domain.verified ? `verified (${domain.method ?? "dns"})` : "not verified"}
            </li>
          ))}
          {domains.data?.length === 0 && <li className="text-muted-foreground">None.</li>}
        </ul>
        <form className="flex flex-wrap items-end gap-3" onSubmit={onSubmit} noValidate>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="admin-domain">Domain</Label>
            <Input id="admin-domain" name="admin-domain" placeholder="corp.internal" />
          </div>
          <Button type="submit" variant="outline" disabled={verify.isPending}>
            Verify domain
          </Button>
        </form>
        {verify.isSuccess && <Notice>Verified.</Notice>}
        <FormError
          message={
            verify.error
              ? errorMessage(verify.error)
              : domains.error
                ? errorMessage(domains.error)
                : null
          }
        />
      </CardContent>
    </Card>
  );
}
