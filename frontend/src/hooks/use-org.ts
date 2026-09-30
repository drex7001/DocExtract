import { getRouteApi } from "@tanstack/react-router";

import { orgHeader } from "@/api/client";

const orgRoute = getRouteApi("/_authed/o/$slug");

/** The current organization (from the `/o/$slug` loader), its header for API calls, and permissions. */
export function useOrg() {
  const org = orgRoute.useLoaderData();
  return {
    org,
    slug: org.slug,
    params: orgHeader(org.slug),
    can: (permission: string) => org.permissions.includes(permission),
  };
}
