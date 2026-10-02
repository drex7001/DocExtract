import { createFileRoute, notFound } from "@tanstack/react-router";

import { BusinessTab } from "@/components/admin/business-tab";
import { LicenceCard } from "@/components/admin/licence-card";
import { OperationsTab } from "@/components/admin/operations-tab";
import { OperatorLogTab, OrgsTab } from "@/components/admin/orgs-tab";
import { AppShell } from "@/components/app-shell";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

type Section = "business" | "operations" | "orgs" | "log";
const SECTIONS: Section[] = ["business", "operations", "orgs", "log"];

// The operator console (§15.2): platform admins only (the API answers 404 to anyone else as well).
export const Route = createFileRoute("/_authed/admin/")({
  beforeLoad: ({ context }) => {
    if (!context.user.is_platform_admin) {
      throw notFound();
    }
  },
  validateSearch: (search: Record<string, unknown>): { tab?: Section } => ({
    tab: SECTIONS.find((tab) => tab === search.tab),
  }),
  component: AdminPage,
});

function AdminPage() {
  const { tab = "business" } = Route.useSearch();
  const navigate = Route.useNavigate();
  return (
    <AppShell>
      <div className="flex flex-col gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Operator console</h1>
          <p className="text-sm text-muted-foreground">
            Across every organization. Actions on an organization are recorded in its own audit log.
          </p>
        </div>
        <LicenceCard />
        <Tabs
          value={tab}
          onValueChange={(value) => {
            void navigate({ search: { tab: value as Section } });
          }}
        >
          <TabsList>
            <TabsTrigger value="business">Business</TabsTrigger>
            <TabsTrigger value="operations">Operations</TabsTrigger>
            <TabsTrigger value="orgs">Organizations</TabsTrigger>
            <TabsTrigger value="log">Operator log</TabsTrigger>
          </TabsList>
          <TabsContent value="business">
            <BusinessTab />
          </TabsContent>
          <TabsContent value="operations">
            <OperationsTab />
          </TabsContent>
          <TabsContent value="orgs">
            <OrgsTab />
          </TabsContent>
          <TabsContent value="log">
            <OperatorLogTab />
          </TabsContent>
        </Tabs>
      </div>
    </AppShell>
  );
}
