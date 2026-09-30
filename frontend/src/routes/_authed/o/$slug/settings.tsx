import { createFileRoute } from "@tanstack/react-router";

import { AuditLogCard } from "@/components/settings/audit-log-card";
import { GeneralCard } from "@/components/settings/general-card";
import { MembersCard } from "@/components/settings/members-card";
import { ProcessingCard, RetentionCard } from "@/components/settings/processing-card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useOrg } from "@/hooks/use-org";

type Section = "general" | "members" | "processing" | "audit";

export const Route = createFileRoute("/_authed/o/$slug/settings")({
  validateSearch: (search: Record<string, unknown>): { tab?: Section } => ({
    tab: (["general", "members", "processing", "audit"] as const).find((tab) => tab === search.tab),
  }),
  component: SettingsPage,
});

/** Settings (Appendix D): organization, members & invitations, processing, retention, audit log. */
function SettingsPage() {
  const { can } = useOrg();
  const { tab = "general" } = Route.useSearch();
  const navigate = Route.useNavigate();
  return (
    <div className="flex max-w-4xl flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
        <p className="text-sm text-muted-foreground">
          Storage and bring-your-own LLM keys arrive with self-host packaging.
        </p>
      </div>
      <Tabs
        value={tab}
        onValueChange={(value) => {
          void navigate({ search: { tab: value as Section } });
        }}
      >
        <TabsList>
          <TabsTrigger value="general">Organization</TabsTrigger>
          <TabsTrigger value="members">Members</TabsTrigger>
          <TabsTrigger value="processing">Processing</TabsTrigger>
          {can("audit:read") && <TabsTrigger value="audit">Audit log</TabsTrigger>}
        </TabsList>
        <TabsContent value="general">
          <GeneralCard />
        </TabsContent>
        <TabsContent value="members">
          <MembersCard />
        </TabsContent>
        <TabsContent value="processing" className="flex flex-col gap-4">
          <ProcessingCard />
          <RetentionCard />
        </TabsContent>
        {can("audit:read") && (
          <TabsContent value="audit">
            <AuditLogCard />
          </TabsContent>
        )}
      </Tabs>
    </div>
  );
}
