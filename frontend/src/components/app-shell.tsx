import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import {
  FileText,
  Inbox,
  KeyRound,
  LayoutDashboard,
  LayoutTemplate,
  Settings,
  UserRound,
  Webhook,
} from "lucide-react";
import type { ReactNode } from "react";

import type { CurrentOrg } from "@/api/client";
import { SignOutButton } from "@/components/sign-out-button";
import { Badge } from "@/components/ui/badge";
import { useMeta } from "@/hooks/use-meta";
import { myOrgsQuery, useSession } from "@/hooks/use-session";

// Sections of the dashboard (ARCHITECTURE.md Appendix D); each becomes a link as it ships (M6+).
const upcoming = [
  { label: "Documents", icon: FileText },
  { label: "Review queue", icon: Inbox },
  { label: "Templates", icon: LayoutTemplate },
  { label: "API keys", icon: KeyRound },
  { label: "Webhooks", icon: Webhook },
  { label: "Settings", icon: Settings },
];

const NEW_ORG = "__new__";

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
            <Link
              to="/o/$slug"
              params={{ slug: org.slug }}
              className="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-accent"
              activeProps={{ className: "bg-accent font-medium" }}
              activeOptions={{ exact: true }}
            >
              <LayoutDashboard className="size-4" aria-hidden />
              Overview
            </Link>
          ) : (
            <Link
              to="/"
              className="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-accent"
            >
              <LayoutDashboard className="size-4" aria-hidden />
              Overview
            </Link>
          )}
          {upcoming.map(({ label, icon: Icon }) => (
            <span
              key={label}
              aria-disabled="true"
              title="Coming soon"
              className="flex cursor-not-allowed items-center gap-2 rounded-md px-2 py-1.5 text-sm text-muted-foreground/70"
            >
              <Icon className="size-4" aria-hidden />
              {label}
            </span>
          ))}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 items-center justify-between gap-4 border-b px-6">
          <span className="font-semibold tracking-tight md:hidden">DocExtract</span>
          <div className="ml-auto flex items-center gap-3">
            {meta.data && (
              <Badge variant="outline" className="capitalize">
                {meta.data.edition} · v{meta.data.version}
              </Badge>
            )}
            {user && (
              <Link
                to="/account"
                className="flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
                title={user.email}
              >
                <UserRound className="size-4" aria-hidden />
                {user.name || user.email}
              </Link>
            )}
            <SignOutButton />
          </div>
        </header>
        <main className="flex-1 p-6">{children}</main>
      </div>
    </div>
  );
}
