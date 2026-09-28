import { createFileRoute, Outlet, redirect } from "@tanstack/react-router";

import { sessionQuery } from "@/hooks/use-session";

// Every signed-in page lives under this pathless layout: no session → the login page, then back.
export const Route = createFileRoute("/_authed")({
  beforeLoad: async ({ context, location }) => {
    const session = await context.queryClient.query(sessionQuery);
    if (!session.user) {
      throw redirect({ to: "/login", search: { next: location.href } });
    }
    return { user: session.user };
  },
  component: Outlet,
});
