import { createFileRoute, redirect } from "@tanstack/react-router";

import { lastOrg, myOrgsQuery } from "@/hooks/use-session";

// `/` → the organization used last (or the first one); no organization yet → onboarding.
export const Route = createFileRoute("/_authed/")({
  beforeLoad: async ({ context }) => {
    const orgs = await context.queryClient.query(myOrgsQuery);
    if (orgs.length === 0) {
      throw redirect({ to: "/onboarding" });
    }
    const remembered = lastOrg();
    const slug = orgs.find((org) => org.slug === remembered)?.slug ?? orgs[0]?.slug ?? "";
    throw redirect({ to: "/o/$slug", params: { slug } });
  },
});
