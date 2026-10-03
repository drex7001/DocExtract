import { useQuery } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";

import { api, unwrap } from "@/api/client";
import { AuthPage, FormError } from "@/components/auth-page";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/status")({
  component: StatusPage,
});

type ComponentStatus = "operational" | "degraded";

const COMPONENTS: { key: "api" | "extraction"; name: string; degraded: string }[] = [
  { key: "api", name: "API and dashboard", degraded: "Some requests may fail." },
  {
    key: "extraction",
    name: "Document extraction",
    degraded:
      "Our AI providers are unavailable. Uploads are accepted and queued; they are processed as soon as a provider is back.",
  },
];

/** Public service status (§18 degraded modes): no sign-in, refreshed every 30 seconds. */
function StatusPage() {
  const status = useQuery({
    queryKey: ["status"],
    queryFn: async () => unwrap(await api.GET("/api/internal/status")),
    refetchInterval: 30_000,
  });
  const data = status.data;
  return (
    <AuthPage
      title={
        data === undefined
          ? "Service status"
          : data.status === "operational"
            ? "All systems operational"
            : "Degraded service"
      }
      description={
        data ? `Checked ${formatDateTime(data.checked_at)}` : "Checking the service status…"
      }
    >
      {status.isError && (
        <FormError message={`The status can't be read right now: ${errorMessage(status.error)}`} />
      )}
      {data && (
        <ul className="flex flex-col gap-3">
          {COMPONENTS.map((component) => (
            <StatusRow
              key={component.key}
              name={component.name}
              status={data[component.key]}
              degraded={component.degraded}
            />
          ))}
        </ul>
      )}
    </AuthPage>
  );
}

function StatusRow({
  name,
  status,
  degraded,
}: {
  name: string;
  status: ComponentStatus;
  degraded: string;
}) {
  const ok = status === "operational";
  return (
    <li className="flex flex-col gap-1">
      <div className="flex items-center justify-between gap-3 text-sm">
        <span className="font-medium">{name}</span>
        <span
          className={cn(
            "rounded-full px-2 py-0.5 text-xs font-medium",
            ok
              ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
              : "bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-300",
          )}
        >
          {ok ? "Operational" : "Degraded"}
        </span>
      </div>
      {!ok && <p className="text-xs text-muted-foreground">{degraded}</p>}
    </li>
  );
}
