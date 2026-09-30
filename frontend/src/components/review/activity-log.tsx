import { useQuery } from "@tanstack/react-query";

import type { ActivityEvent } from "@/api/client";
import { FormError } from "@/components/auth-page";
import { activityQuery } from "@/hooks/use-documents";
import { errorMessage } from "@/lib/errors";
import { formatDateTime, plural } from "@/lib/format";

function str(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  return typeof value === "string" || typeof value === "number" || typeof value === "boolean"
    ? String(value)
    : JSON.stringify(value);
}

function describe(event: ActivityEvent): string {
  const detail = event.detail;
  const by = event.actor ? ` by ${event.actor}` : "";
  switch (event.type) {
    case "uploaded":
      return `Uploaded${by} (${str(detail.source)})${
        typeof detail.pages === "number" ? ` · ${plural(detail.pages, "page")}` : ""
      }`;
    case "llm_call": {
      const error = detail.error_class ? ` (${str(detail.error_class)})` : "";
      const fallback =
        Number(detail.fallback_depth) > 0 ? ` · fallback ${str(detail.fallback_depth)}` : "";
      return `${event.action}: ${str(detail.provider)} / ${str(detail.model)} · ${str(detail.status)}${error} · ${str(
        detail.latency_ms,
      )} ms · $${str(detail.cost_usd)}${fallback}`;
    }
    case "result": {
      const passed = detail.passed === true ? "validation passed" : "validation failed";
      return `Run ${str(event.run)} result from ${str(detail.provider)} / ${str(detail.model)}: ${passed}`;
    }
    case "webhook":
      return `Webhook ${event.action}: ${str(detail.status)} after ${str(detail.attempts)} ${
        detail.attempts === 1 ? "attempt" : "attempts"
      }${detail.last_status_code ? ` (HTTP ${str(detail.last_status_code)})` : ""}`;
    case "audit":
      switch (event.action) {
        case "extraction.corrected": {
          const fields = Array.isArray(detail.fields) ? (detail.fields as unknown[]).map(str) : [];
          return `Corrections saved${by}${fields.length ? `: ${fields.join(", ")}` : " (no field changed)"}`;
        }
        case "extraction.approved":
          return `Approved${by}${detail.corrected === true ? " with corrections" : ""}`;
        case "extraction.rerun":
          return `Re-run${by} as run ${str(detail.run)}: ${str(detail.template)}${
            detail.version ? ` v${str(detail.version)}` : ""
          } on the ${str(detail.route)} route`;
        default:
          return `${event.action}${by}`;
      }
  }
}

/** What happened to the document: upload, model calls, results, reviews, re-runs, webhooks. */
export function ActivityLog({ slug, id, version }: { slug: string; id: string; version: string }) {
  const activity = useQuery(activityQuery(slug, id, version));
  if (activity.isError) {
    return <FormError message={errorMessage(activity.error)} />;
  }
  if (!activity.data) {
    return <p className="text-sm text-muted-foreground">Loading…</p>;
  }
  return (
    <ol className="flex flex-col gap-2 border-l pl-4">
      {activity.data.events.map((event, index) => (
        <li key={index} className="relative text-sm">
          <span className="absolute top-1.5 -left-[21px] size-2.5 rounded-full border bg-background" />
          <p>{describe(event)}</p>
          <p className="text-xs text-muted-foreground">{formatDateTime(event.at)}</p>
        </li>
      ))}
    </ol>
  );
}
