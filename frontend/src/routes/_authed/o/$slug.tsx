import { createFileRoute, notFound, Outlet } from "@tanstack/react-router";

import { ApiError } from "@/api/client";
import { AppShell } from "@/components/app-shell";
import { currentOrgQuery, rememberOrg } from "@/hooks/use-session";

// The organization is part of the URL (D-013); every API call below sends it as X-DocExtract-Org.
export const Route = createFileRoute("/_authed/o/$slug")({
  loader: async ({ context, params }) => {
    try {
      const org = await context.queryClient.query(currentOrgQuery(params.slug));
      rememberOrg(org.slug);
      return org;
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        throw notFound();
      }
      throw error;
    }
  },
  component: OrgLayout,
});

function OrgLayout() {
  const org = Route.useLoaderData();
  return (
    <AppShell org={org}>
      <Outlet />
    </AppShell>
  );
}
