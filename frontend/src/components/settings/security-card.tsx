import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";

import {
  api,
  type Domain,
  type NewScimToken,
  orgHeader,
  type Scim,
  type Sso,
  unwrap,
} from "@/api/client";
import { FormError, Notice } from "@/components/auth-page";
import { ErrorNotice, PlanNotice } from "@/components/billing/error-notice";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useMeta } from "@/hooks/use-meta";
import { useOrg } from "@/hooks/use-org";
import { rolesQuery } from "@/hooks/use-roles";
import { copyText } from "@/lib/clipboard";
import { editionProvides, enterpriseAllows } from "@/lib/edition";
import { errorMessage } from "@/lib/errors";
import { formatDate, formatDateTime } from "@/lib/format";
import { formText } from "@/lib/forms";
import { BUILTIN_ROLES, parseRoleValue, roleValue } from "@/lib/roles";

/** Require two-factor authentication for every member (M10). */
export function TwoFactorCard() {
  const { slug, can } = useOrg();
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["org-security", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/security", { params: orgHeader(slug) })),
  });
  const save = useMutation({
    mutationFn: async (require_two_factor: boolean) =>
      unwrap(
        await api.PATCH("/api/internal/org/security", {
          params: orgHeader(slug),
          body: { require_two_factor },
        }),
      ),
    onSuccess: (data) => {
      queryClient.setQueryData(["org-security", slug], data);
    },
  });
  const editable = can("security:manage");
  const data = query.data;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Two-factor authentication</CardTitle>
        <CardDescription>
          Members without an authenticator app can't open this organization until they turn it on in
          their account settings.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {data && (
          <>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={data.require_two_factor}
                disabled={!editable || save.isPending}
                onChange={(event) => {
                  save.mutate(event.target.checked);
                }}
              />
              Require two-factor authentication
            </label>
            <p className="text-xs text-muted-foreground">
              {data.members_without_two_factor === 0
                ? "Every member has it on."
                : `${data.members_without_two_factor} member(s) haven't turned it on yet.`}
            </p>
          </>
        )}
        <ErrorNotice error={save.error ?? query.error} />
      </CardContent>
    </Card>
  );
}

function useInvalidate(keys: unknown[][]) {
  const queryClient = useQueryClient();
  return async () => {
    for (const key of keys) {
      await queryClient.invalidateQueries({ queryKey: key });
    }
  };
}

/** Email domains SAML and SCIM may act on (D-041), proven with a DNS TXT record. */
export function DomainsCard() {
  const { slug } = useOrg();
  const invalidate = useInvalidate([
    ["domains", slug],
    ["sso", slug],
  ]);
  const domains = useQuery({
    queryKey: ["domains", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/domains", { params: orgHeader(slug) })),
  });
  const claim = useMutation({
    mutationFn: async (domain: string) =>
      unwrap(
        await api.POST("/api/internal/org/domains", { params: orgHeader(slug), body: { domain } }),
      ),
    onSuccess: invalidate,
  });
  const verify = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.POST("/api/internal/org/domains/{domain_id}/verify", {
          params: { ...orgHeader(slug), path: { domain_id: id } },
        }),
      ),
    onSuccess: invalidate,
  });
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/internal/org/domains/{domain_id}", {
          params: { ...orgHeader(slug), path: { domain_id: id } },
        }),
      ),
    onSuccess: invalidate,
  });

  function onClaim(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const formElement = event.currentTarget;
    claim.mutate(formText(new FormData(formElement), "domain"), {
      onSuccess: () => {
        formElement.reset();
      },
    });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Verified domains</CardTitle>
        <CardDescription>
          Single sign-on and SCIM only sign in or create people whose email is on a verified domain.
          Publish the TXT record shown, then verify.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {domains.isError && <FormError message={errorMessage(domains.error)} />}
        <ul className="flex flex-col divide-y rounded-lg border">
          {(domains.data ?? []).map((domain: Domain) => (
            <li key={domain.id} className="flex flex-col gap-2 px-3 py-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{domain.domain}</span>
                {domain.verified ? (
                  <Badge>Verified{domain.method === "operator" ? " by an operator" : ""}</Badge>
                ) : (
                  <Badge variant="outline">Not verified</Badge>
                )}
                <span className="flex-1" />
                {!domain.verified && (
                  <Button
                    size="sm"
                    onClick={() => {
                      verify.mutate(domain.id);
                    }}
                    disabled={verify.isPending}
                  >
                    Verify
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    remove.mutate(domain.id);
                  }}
                >
                  Remove
                </Button>
              </div>
              {!domain.verified && (
                <p className="text-xs text-muted-foreground">
                  TXT record on <code>{domain.record.name}</code>:{" "}
                  <code className="break-all">{domain.record.value}</code>
                </p>
              )}
            </li>
          ))}
          {domains.data?.length === 0 && (
            <li className="px-3 py-3 text-sm text-muted-foreground">No domains yet.</li>
          )}
        </ul>
        <form className="flex flex-wrap items-end gap-3" onSubmit={onClaim} noValidate>
          <div className="flex min-w-64 flex-1 flex-col gap-1.5">
            <Label htmlFor="domain">Domain</Label>
            <Input id="domain" name="domain" placeholder="example.com" required />
          </div>
          <Button type="submit" disabled={claim.isPending}>
            Add domain
          </Button>
        </form>
        <ErrorNotice error={claim.error ?? verify.error ?? remove.error} />
      </CardContent>
    </Card>
  );
}

function CopyRow({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs font-medium text-muted-foreground">{label}</span>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 truncate rounded bg-muted px-2 py-1 text-xs">{value}</code>
        <Button
          size="sm"
          variant="outline"
          onClick={() => {
            void copyText(value).then(setCopied);
          }}
        >
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}

/** SAML single sign-on: the identity provider, the default role for new members, enforcement. */
export function SamlCard() {
  const { org, slug } = useOrg();
  const meta = useMeta();
  const queryClient = useQueryClient();
  const sso = useQuery({
    queryKey: ["sso", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/sso", { params: orgHeader(slug) })),
  });
  const roles = useQuery(rolesQuery(slug));
  const save = useMutation({
    mutationFn: async (body: Record<string, unknown>) =>
      unwrap(await api.PUT("/api/internal/org/sso", { params: orgHeader(slug), body })),
    onSuccess: (data: Sso) => {
      queryClient.setQueryData(["sso", slug], data);
    },
  });
  const ssoAllowed = enterpriseAllows(meta.data, org, "sso");
  const customAllowed = enterpriseAllows(meta.data, org, "custom_roles");
  const data = sso.data;

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const metadata = formText(form, "metadata_xml");
    const choice = parseRoleValue(formText(form, "default_role"));
    save.mutate({
      ...(metadata ? { metadata_xml: metadata } : {}),
      email_attribute: formText(form, "email_attribute"),
      name_attribute: formText(form, "name_attribute"),
      default_role: choice?.role ?? "reviewer",
      default_custom_role_id: choice?.custom_role_id ?? null,
      saml_enabled: form.get("saml_enabled") === "on",
      enforce_sso: form.get("enforce_sso") === "on",
    });
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>SAML single sign-on</CardTitle>
        <CardDescription>
          Members sign in through your identity provider (Okta, Entra ID, Google Workspace…). New
          people on a verified domain get an account and the default role on first sign-in.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {!ssoAllowed && (
          <PlanNotice>SAML single sign-on comes with the Enterprise plan.</PlanNotice>
        )}
        {sso.isError && <FormError message={errorMessage(sso.error)} />}
        {data && (
          <>
            <div className="flex flex-col gap-3 rounded-lg border p-3">
              <span className="text-sm font-medium">For your identity provider</span>
              <CopyRow label="Entity ID (audience)" value={data.service_provider.entity_id} />
              <CopyRow label="ACS URL (reply URL)" value={data.service_provider.acs_url} />
              <CopyRow label="Metadata URL" value={data.service_provider.metadata_url} />
              <p className="text-xs text-muted-foreground">
                Name ID: the email address. Sign assertions (SHA-256); don't encrypt them.
              </p>
            </div>
            <form
              key={JSON.stringify(data)}
              className="flex flex-col gap-4"
              onSubmit={onSubmit}
              noValidate
            >
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="metadata_xml">Identity provider metadata (XML)</Label>
                <Textarea
                  id="metadata_xml"
                  name="metadata_xml"
                  rows={4}
                  placeholder={
                    data.idp_entity_id
                      ? `Configured: ${data.idp_entity_id}. Paste new metadata to replace it.`
                      : "<md:EntityDescriptor …>"
                  }
                  disabled={!ssoAllowed}
                />
                {data.certificates.map((certificate) => (
                  <p key={certificate.sha256} className="text-xs text-muted-foreground">
                    Signing certificate {certificate.subject}, valid until{" "}
                    {formatDate(certificate.not_after)}
                  </p>
                ))}
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="email_attribute">Email attribute (optional)</Label>
                  <Input
                    id="email_attribute"
                    name="email_attribute"
                    defaultValue={data.email_attribute ?? ""}
                    placeholder="email"
                    disabled={!ssoAllowed}
                  />
                </div>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="name_attribute">Name attribute (optional)</Label>
                  <Input
                    id="name_attribute"
                    name="name_attribute"
                    defaultValue={data.name_attribute ?? ""}
                    placeholder="displayName"
                    disabled={!ssoAllowed}
                  />
                </div>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="default_role">Role of new members (SSO and SCIM)</Label>
                <NativeSelect
                  id="default_role"
                  name="default_role"
                  className="w-56"
                  defaultValue={roleValue(data.default_role, data.default_custom_role?.id)}
                >
                  {BUILTIN_ROLES.filter((role) => role.value !== "owner").map((role) => (
                    <option key={role.value} value={role.value}>
                      {role.label}
                    </option>
                  ))}
                  {(roles.data?.custom ?? []).map((role) => (
                    <option
                      key={role.id}
                      value={roleValue("custom", role.id)}
                      disabled={!customAllowed}
                    >
                      {role.name}
                    </option>
                  ))}
                </NativeSelect>
              </div>
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  name="saml_enabled"
                  defaultChecked={data.saml_enabled}
                  disabled={!ssoAllowed}
                />
                Turn on SAML sign-in
                {data.verified_domains.length === 0 && (
                  <span className="text-xs text-muted-foreground">(verify a domain first)</span>
                )}
              </label>
              <label className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  name="enforce_sso"
                  defaultChecked={data.enforce_sso}
                  disabled={!ssoAllowed}
                  className="mt-1"
                />
                <span>
                  Require SAML for members on{" "}
                  {data.verified_domains.join(", ") || "verified domains"}
                  <span className="block text-xs text-muted-foreground">
                    Their password and Google / Microsoft sign-ins stop working; owners keep their
                    password in case the identity provider is down.
                  </span>
                </span>
              </label>
              <ErrorNotice error={save.error} />
              {save.isSuccess && <Notice>Saved.</Notice>}
              <Button type="submit" className="self-start" disabled={save.isPending}>
                Save
              </Button>
            </form>
          </>
        )}
      </CardContent>
    </Card>
  );
}

/** SCIM provisioning: the base URL, tokens and groups mapped to roles. */
export function ScimCard() {
  const { org, slug } = useOrg();
  const meta = useMeta();
  const queryClient = useQueryClient();
  const scim = useQuery({
    queryKey: ["scim", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/scim", { params: orgHeader(slug) })),
    enabled: enterpriseAllows(meta.data, org, "scim"),
  });
  const roles = useQuery(rolesQuery(slug));
  const [created, setCreated] = useState<NewScimToken | null>(null);
  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["scim", slug] });
  };
  const createToken = useMutation({
    mutationFn: async (name: string) =>
      unwrap(
        await api.POST("/api/internal/org/scim/tokens", {
          params: orgHeader(slug),
          body: { name },
        }),
      ),
    onSuccess: async (token) => {
      setCreated(token);
      await refresh();
    },
  });
  const revoke = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/internal/org/scim/tokens/{token_id}", {
          params: { ...orgHeader(slug), path: { token_id: id } },
        }),
      ),
    onSuccess: refresh,
  });
  const mapGroup = useMutation({
    mutationFn: async ({ id, value }: { id: string; value: string }) => {
      const choice = value ? parseRoleValue(value) : null;
      return unwrap(
        await api.PATCH("/api/internal/org/scim/groups/{group_id}", {
          params: { ...orgHeader(slug), path: { group_id: id } },
          body: {
            role: (choice?.role ?? null) as "admin" | "developer" | "reviewer" | "custom" | null,
            custom_role_id: choice?.custom_role_id ?? null,
          },
        }),
      );
    },
    onSuccess: (data: Scim) => {
      queryClient.setQueryData(["scim", slug], data);
    },
  });

  if (!enterpriseAllows(meta.data, org, "scim")) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>SCIM provisioning</CardTitle>
        </CardHeader>
        <CardContent>
          <PlanNotice>SCIM provisioning comes with the Enterprise plan.</PlanNotice>
        </CardContent>
      </Card>
    );
  }
  const data = scim.data;
  return (
    <Card>
      <CardHeader>
        <CardTitle>SCIM provisioning</CardTitle>
        <CardDescription>
          Your identity provider adds, updates and removes members. Map its groups to roles below.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {data && (
          <>
            <CopyRow label="SCIM base URL" value={data.base_url} />
            <p className="text-sm text-muted-foreground">
              {data.active_users} active of {data.users} provisioned people.
            </p>
            {created && (
              <Notice>
                New token for {created.name} — copy it now, it isn't shown again:{" "}
                <code className="break-all">{created.token}</code>
              </Notice>
            )}
            <ul className="flex flex-col divide-y rounded-lg border">
              {data.tokens.map((token) => (
                <li key={token.id} className="flex items-center gap-3 px-3 py-2 text-sm">
                  <span className="flex-1">
                    {token.name}{" "}
                    <code className="text-xs text-muted-foreground">{token.prefix}…</code>
                    <span className="block text-xs text-muted-foreground">
                      {token.last_used_at
                        ? `Last used ${formatDateTime(token.last_used_at)}`
                        : "Never used"}
                    </span>
                  </span>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      revoke.mutate(token.id);
                    }}
                  >
                    Revoke
                  </Button>
                </li>
              ))}
            </ul>
            <Button
              className="self-start"
              variant="outline"
              disabled={createToken.isPending}
              onClick={() => {
                createToken.mutate("Identity provider");
              }}
            >
              New token
            </Button>
            {data.groups.length > 0 && (
              <div className="flex flex-col gap-2">
                <span className="text-sm font-medium">Groups</span>
                {data.groups.map((group) => (
                  <div key={group.id} className="flex flex-wrap items-center gap-3 text-sm">
                    <span className="min-w-48 flex-1">
                      {group.display_name}{" "}
                      <span className="text-muted-foreground">({group.members})</span>
                    </span>
                    <NativeSelect
                      aria-label={`Role for ${group.display_name}`}
                      className="w-48"
                      value={group.role ? roleValue(group.role, group.custom_role?.id) : ""}
                      onChange={(event) => {
                        mapGroup.mutate({ id: group.id, value: event.target.value });
                      }}
                    >
                      <option value="">No role</option>
                      {BUILTIN_ROLES.filter((role) => role.value !== "owner").map((role) => (
                        <option key={role.value} value={role.value}>
                          {role.label}
                        </option>
                      ))}
                      {(roles.data?.custom ?? []).map((role) => (
                        <option key={role.id} value={roleValue("custom", role.id)}>
                          {role.name}
                        </option>
                      ))}
                    </NativeSelect>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
        <ErrorNotice error={createToken.error ?? revoke.error ?? mapGroup.error ?? scim.error} />
      </CardContent>
    </Card>
  );
}

/** Settings → Security: 2FA for everyone; with Enterprise, domains, SAML and SCIM. */
export function SecuritySettings() {
  const { org } = useOrg();
  const meta = useMeta();
  const edition = editionProvides(meta.data, "sso") || editionProvides(meta.data, "scim");
  const plan = enterpriseAllows(meta.data, org, "sso") || enterpriseAllows(meta.data, org, "scim");
  return (
    <div className="flex flex-col gap-4">
      <TwoFactorCard />
      {!edition && (
        <p className="rounded-md border border-dashed px-3 py-2 text-sm text-muted-foreground">
          SAML single sign-on and SCIM provisioning come with DocExtract Enterprise (a licence key
          on self-hosted instances).
        </p>
      )}
      {edition && !plan && (
        <PlanNotice>
          SAML single sign-on and SCIM provisioning come with the Enterprise plan.
        </PlanNotice>
      )}
      {edition && plan && (
        <>
          <DomainsCard />
          <SamlCard />
          <ScimCard />
        </>
      )}
    </div>
  );
}
