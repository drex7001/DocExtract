import { createFileRoute } from "@tanstack/react-router";

import { AuditLogCard } from "@/components/settings/audit-log-card";
import { GeneralCard } from "@/components/settings/general-card";
import { LlmKeysCard } from "@/components/settings/llm-keys-card";
import { MembersCard } from "@/components/settings/members-card";
import { ProcessingCard, RetentionCard } from "@/components/settings/processing-card";
import { RolesCard } from "@/components/settings/roles-card";
import { SecuritySettings } from "@/components/settings/security-card";
import { StorageCard } from "@/components/settings/storage-card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useOrg } from "@/hooks/use-org";

const SECTIONS = [
  "general",
  "members",
  "roles",
  "processing",
  "security",
  "storage",
  "llm",
  "audit",
] as const;
type Section = (typeof SECTIONS)[number];

export const Route = createFileRoute("/_authed/o/$slug/settings")({
  validateSearch: (search: Record<string, unknown>): { tab?: Section } => ({
    tab: SECTIONS.find((tab) => tab === search.tab),
  }),
  component: SettingsPage,
});

/** Settings (Appendix D): organization, members & invitations, roles, processing, retention, security (2FA, SSO,
 * SCIM), storage, LLM keys, audit log. */
function SettingsPage() {
  const { can } = useOrg();
  const { tab = "general" } = Route.useSearch();
  const navigate = Route.useNavigate();
  const security = can("security:manage");
  return (
    <div className="flex max-w-4xl flex-col gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
      </div>
      <Tabs
        value={tab}
        onValueChange={(value) => {
          void navigate({ search: { tab: value as Section } });
        }}
      >
        <TabsList className="flex-wrap">
          <TabsTrigger value="general">Organization</TabsTrigger>
          <TabsTrigger value="members">Members</TabsTrigger>
          <TabsTrigger value="roles">Roles</TabsTrigger>
          <TabsTrigger value="processing">Processing</TabsTrigger>
          {security && <TabsTrigger value="security">Security</TabsTrigger>}
          {security && <TabsTrigger value="storage">Storage</TabsTrigger>}
          {security && <TabsTrigger value="llm">LLM keys</TabsTrigger>}
          {can("audit:read") && <TabsTrigger value="audit">Audit log</TabsTrigger>}
        </TabsList>
        <TabsContent value="general">
          <GeneralCard />
        </TabsContent>
        <TabsContent value="members">
          <MembersCard />
        </TabsContent>
        <TabsContent value="roles">
          <RolesCard />
        </TabsContent>
        <TabsContent value="processing" className="flex flex-col gap-4">
          <ProcessingCard />
          <RetentionCard />
        </TabsContent>
        {security && (
          <>
            <TabsContent value="security">
              <SecuritySettings />
            </TabsContent>
            <TabsContent value="storage">
              <StorageCard />
            </TabsContent>
            <TabsContent value="llm">
              <LlmKeysCard />
            </TabsContent>
          </>
        )}
        {can("audit:read") && (
          <TabsContent value="audit">
            <AuditLogCard />
          </TabsContent>
        )}
      </Tabs>
    </div>
  );
}
