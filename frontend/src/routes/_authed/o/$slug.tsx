import { createFileRoute, Link, notFound, Outlet } from "@tanstack/react-router";

import { ApiError } from "@/api/client";
import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
      {org.two_factor_required ? <TwoFactorRequired name={org.name} /> : <Outlet />}
    </AppShell>
  );
}

/** The organization requires 2FA and this member hasn't turned it on: nothing else opens until they do. */
function TwoFactorRequired({ name }: { name: string }) {
  return (
    <Card className="max-w-lg">
      <CardHeader>
        <CardTitle>Turn on two-factor authentication</CardTitle>
        <CardDescription>
          {name} requires two-factor authentication. Set up an authenticator app in your account,
          then come back.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Button asChild>
          <Link to="/account">Set up two-factor authentication</Link>
        </Button>
      </CardContent>
    </Card>
  );
}
