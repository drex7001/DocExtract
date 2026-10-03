import { createFileRoute, redirect } from "@tanstack/react-router";

import { LandingPage } from "@/components/landing/landing-page";
import { lastOrg, myOrgsQuery, sessionQuery } from "@/hooks/use-session";

// `/` is the public front page for signed-out visitors. A signed-in user goes to the organization used last
// (or the first one); with no organization yet → onboarding, or the operator console for a platform operator.
export const Route = createFileRoute("/")({
  beforeLoad: async ({ context }) => {
    const session = await context.queryClient.query(sessionQuery);
    if (!session.user) {
      return;
    }
    const orgs = await context.queryClient.query(myOrgsQuery);
    if (orgs.length === 0) {
      throw redirect({ to: session.user.is_platform_admin ? "/admin" : "/onboarding" });
    }
    const remembered = lastOrg();
    const slug = orgs.find((org) => org.slug === remembered)?.slug ?? orgs[0]?.slug ?? "";
    throw redirect({ to: "/o/$slug", params: { slug } });
  },
  component: LandingPage,
});
