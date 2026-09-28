import { Link } from "@tanstack/react-router";
import {
  FileText,
  Inbox,
  KeyRound,
  LayoutDashboard,
  LayoutTemplate,
  Settings,
  Webhook,
} from "lucide-react";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useMeta } from "@/hooks/use-meta";

// Sections of the dashboard (ARCHITECTURE.md Appendix D); each becomes a link as it ships (M6+).
const upcoming = [
  { label: "Documents", icon: FileText },
  { label: "Review queue", icon: Inbox },
  { label: "Templates", icon: LayoutTemplate },
  { label: "API keys", icon: KeyRound },
  { label: "Webhooks", icon: Webhook },
  { label: "Settings", icon: Settings },
];

export function AppShell({ children }: { children: ReactNode }) {
  const meta = useMeta();

  return (
    <div className="flex min-h-svh">
      <aside className="hidden w-60 shrink-0 flex-col border-r bg-muted/30 md:flex">
        <div className="flex h-14 items-center px-5 font-semibold tracking-tight">DocExtract</div>
        <nav aria-label="Main" className="flex flex-col gap-1 px-3">
          <Link
            to="/"
            className="flex items-center gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-accent"
            activeProps={{ className: "bg-accent font-medium" }}
            activeOptions={{ exact: true }}
          >
            <LayoutDashboard className="size-4" aria-hidden />
            Overview
          </Link>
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
            <Button asChild size="sm" variant="outline">
              <Link to="/login">Sign in</Link>
            </Button>
          </div>
        </header>
        <main className="flex-1 p-6">{children}</main>
      </div>
    </div>
  );
}
