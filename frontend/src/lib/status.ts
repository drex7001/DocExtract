import type { DocumentStatus } from "@/api/client";

export const STATUS_LABELS: Record<DocumentStatus, string> = {
  queued: "Queued",
  processing: "Processing",
  completed: "Completed",
  needs_review: "Needs review",
  approved: "Approved",
  failed: "Failed",
};

export const STATUSES = Object.keys(STATUS_LABELS) as DocumentStatus[];
