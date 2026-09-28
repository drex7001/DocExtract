import { createFileRoute, getRouteApi } from "@tanstack/react-router";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useMeta } from "@/hooks/use-meta";

export const Route = createFileRoute("/_authed/o/$slug/")({
  component: OverviewPage,
});

const orgRoute = getRouteApi("/_authed/o/$slug");

function OverviewPage() {
  const meta = useMeta();
  const org = orgRoute.useLoaderData();

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Overview</h1>
        <p className="text-sm text-muted-foreground">
          Processing metrics, the review queue and usage will appear here.
        </p>
      </div>

      <Card className="max-w-xl">
        <CardHeader>
          <CardTitle>{org.name}</CardTitle>
          <CardDescription>
            You are <span className="font-medium text-foreground">{org.role}</span> in this
            organization.
          </CardDescription>
        </CardHeader>
      </Card>

      <Card className="max-w-xl">
        <CardHeader>
          <CardTitle>Instance</CardTitle>
          <CardDescription>What this DocExtract server reports about itself.</CardDescription>
        </CardHeader>
        <CardContent>
          {meta.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
          {meta.isError && (
            <p role="alert" className="text-sm text-destructive">
              Could not reach the API: {meta.error.message}
            </p>
          )}
          {meta.data && (
            <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 text-sm">
              <dt className="text-muted-foreground">Version</dt>
              <dd>{meta.data.version}</dd>
              <dt className="text-muted-foreground">Edition</dt>
              <dd className="capitalize">{meta.data.edition}</dd>
              <dt className="text-muted-foreground">Deployment</dt>
              <dd>{meta.data.deployment_mode === "cloud" ? "Cloud" : "Self-hosted"}</dd>
              <dt className="text-muted-foreground">Plugins</dt>
              <dd>{meta.data.plugins.length > 0 ? meta.data.plugins.join(", ") : "none"}</dd>
            </dl>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
