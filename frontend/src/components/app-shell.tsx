import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import {
  ChartColumn,
  CreditCard,
  Eye,
  FileText,
  Gauge,
  Inbox,
  KeyRound,
  LayoutDashboard,
  LayoutTemplate,
  type LucideIcon,
  Settings,
  TriangleAlert,
  Upload,
  UserRound,
  Webhook,
} from "lucide-react";
import type { ReactNode } from "react";

import { api, type CurrentOrg, unwrap } from "@/api/client";
import { SignOutButton } from "@/components/sign-out-button";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useMeta } from "@/hooks/use-meta";
import { myOrgsQuery, useSession } from "@/hooks/use-session";

type OrgPath =
  | "/o/$slug"
  | "/o/$slug/documents"
  | "/o/$slug/review"
  | "/o/$slug/upload"
  | "/o/$slug/templates"
  | "/o/$slug/quality"
  | "/o/$slug/usage"
  | "/o/$slug/api-keys"
  | "/o/$slug/webhooks"
  | "/o/$slug/billing"
  | "/o/$slug/settings";

// Sections of the dashboard (ARCHITECTURE.md Appendix D), shown to roles that may use them (D-024).
const sections: {
  label: string;
  to: OrgPath;
  icon: LucideIcon;
  permission: string;
  exact?: boolean;
  billing?: boolean; // only on instances with billing (D-037)
}[] = [
  {
    label: "Overview",
    to: "/o/$slug",
    icon: LayoutDashboard,
    permission: "analytics:read",
    exact: true,
  },
  { label: "Documents", to: "/o/$slug/documents", icon: FileText, permission: "documents:work" },
  { label: "Review queue", to: "/o/$slug/review", icon: Inbox, permission: "documents:work" },
  { label: "Upload", to: "/o/$slug/upload", icon: Upload, permission: "documents:work" },
  {
    label: "Templates",
    to: "/o/$slug/templates",
    icon: LayoutTemplate,
    permission: "templates:read",
  },
  { label: "Quality", to: "/o/$slug/quality", icon: Gauge, permission: "analytics:read" },
  { label: "Usage", to: "/o/$slug/usage", icon: ChartColumn, permission: "analytics:read" },
  { label: "API keys", to: "/o/$slug/api-keys", icon: KeyRound, permission: "api_keys:manage" },
  { label: "Webhooks", to: "/o/$slug/webhooks", icon: Webhook, permission: "webhooks:manage" },
  {
    label: "Billing",
    to: "/o/$slug/billing",
    icon: CreditCard,
    permission: "billing:read",
    billing: true,
  },
  { label: "Settings", to: "/o/$slug/settings", icon: Settings, permission: "org:read" },
];

const NEW_ORG = "__new__";
const linkClass = "flex items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-accent";

function OrgSwitcher({ current }: { current: string }) {
  const orgs = useQuery(myOrgsQuery);
  const navigate = useNavigate();
  return (
    <select
      aria-label="Organization"
      className="h-9 w-full rounded-md border border-input bg-background px-2 text-sm"
      value={current}
      onChange={(event) => {
        const slug = event.target.value;
        void (slug === NEW_ORG
          ? navigate({ to: "/onboarding" })
          : navigate({ to: "/o/$slug", params: { slug } }));
      }}
    >
      {(orgs.data ?? []).map((org) => (
        <option key={org.slug} value={org.slug}>
          {org.name}
        </option>
      ))}
      {!orgs.data?.some((org) => org.slug === current) && (
        <option value={current}>{current}</option>
      )}
      <option value={NEW_ORG}>+ New organization</option>
    </select>
  );
}

function OrgNav({ org, compact = false }: { org: CurrentOrg; compact?: boolean }) {
  const meta = useMeta();
  const billing = meta.data?.billing.enabled ?? false;
  const visible = sections.filter(
    (section) => org.permissions.includes(section.permission) && (!section.billing || billing),
  );
  return (
    <>
      {visible.map(({ label, to, icon: Icon, exact }) => (
        <Link
          key={to}
          to={to}
          params={{ slug: org.slug }}
          className={compact ? `${linkClass} shrink-0` : linkClass}
          activeProps={{ className: "bg-accent font-medium" }}
          activeOptions={{ exact: exact ?? false, includeSearch: false }}
        >
          <Icon className="size-4" aria-hidden />
          {label}
        </Link>
      ))}
    </>
  );
}

/** Shown while documents are answered by the Fake provider: no LLM provider is configured (D-028). */
function FakeProviderBanner() {
  const meta = useMeta();
  if (!meta.data?.llm.fake) {
    return null;
  }
  return (
    <div
      role="alert"
      className="flex items-start gap-2 border-b border-warning-foreground/20 bg-warning px-6 py-2 text-sm text-warning-foreground"
    >
      <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
      <p>
        <span className="font-medium">No LLM provider is configured.</span> Documents are answered
        by the built-in Fake provider: canned answers for the sample documents, empty results for
        everything else. Set a provider key (for example <code>DOCEXTRACT_OPENAI_API_KEY</code>) and
        restart to extract real documents.
      </p>
    </div>
  );
}

/** A platform operator viewing an organization they don't belong to (read-only, audited in its log). */
function ImpersonationBanner({ org }: { org: CurrentOrg }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const stop = useMutation({
    mutationFn: async () => unwrap(await api.DELETE("/api/internal/admin/impersonation")),
    onSuccess: async () => {
      queryClient.removeQueries({ queryKey: ["org", org.slug] });
      await navigate({ to: "/admin" });
    },
  });
  if (!org.read_only) {
    return null;
  }
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-2 border-b border-warning-foreground/20 bg-warning px-6 py-2 text-sm text-warning-foreground"
    >
      <Eye className="size-4 shrink-0" aria-hidden />
      <p className="flex-1">
        <span className="font-medium">Viewing {org.name} as a platform operator.</span> Read-only;
        the organization's audit log records this visit.
      </p>
      <Button
        size="sm"
        variant="outline"
        disabled={stop.isPending}
        onClick={() => {
          stop.mutate();
        }}
      >
        Stop viewing
      </Button>
    </div>
  );
}

export function AppShell({ org, children }: { org?: CurrentOrg; children: ReactNode }) {
  const meta = useMeta();
  const session = useSession();
  const user = session.data?.user;

  return (
    <div className="flex min-h-svh">
      <aside className="hidden w-60 shrink-0 flex-col gap-3 border-r bg-muted/30 md:flex">
        <div className="flex h-14 items-center px-5 font-semibold tracking-tight">DocExtract</div>
        {org && (
          <div className="px-3">
            <OrgSwitcher current={org.slug} />
          </div>
        )}
        <nav aria-label="Main" className="flex flex-col gap-1 px-3">
          {org ? (
            <OrgNav org={org} />
          ) : (
            <Link to="/" className={linkClass}>
              <LayoutDashboard className="size-4" aria-hidden />
              Overview
            </Link>
          )}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 items-center justify-between gap-4 border-b px-6">
          <span className="font-semibold tracking-tight md:hidden">DocExtract</span>
          <div className="ml-auto flex items-center gap-3">
            {meta.data && (
              <Badge variant="outline" className="hidden capitalize sm:inline-flex">
                {meta.data.edition} · v{meta.data.version}
              </Badge>
            )}
            {user?.is_platform_admin && (
              <Link
                to="/admin"
                className="text-sm text-muted-foreground hover:text-foreground"
                activeProps={{ className: "font-medium text-foreground" }}
              >
                Operator console
              </Link>
            )}
            {user && (
              <Link
                to="/account"
                className="flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
                title={user.email}
              >
                <UserRound className="size-4" aria-hidden />
                <span className="hidden sm:inline">{user.name || user.email}</span>
              </Link>
            )}
            <SignOutButton />
          </div>
        </header>
        {org && (
          <nav
            aria-label="Sections"
            className="flex gap-1 overflow-x-auto border-b px-3 py-2 md:hidden"
          >
            <OrgNav org={org} compact />
          </nav>
        )}
        {org && <ImpersonationBanner org={org} />}
        <FakeProviderBanner />
        <main className="min-w-0 flex-1 p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
}
