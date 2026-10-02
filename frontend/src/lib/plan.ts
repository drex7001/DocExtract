import type { CurrentOrg } from "@/api/client";

/** Error codes that a bigger plan or more credits would fix (D-037). */
const PLAN_ERROR_CODES = new Set([
  "insufficient_credits",
  "feature_not_in_plan",
  "plan_limit_reached",
]);

export function isPlanErrorCode(code: string | null | undefined): boolean {
  return code != null && PLAN_ERROR_CODES.has(code);
}

/** Whether the organization's plan includes a feature; true without billing (nothing is limited). */
export function planAllows(org: CurrentOrg, feature: string): boolean {
  return !org.plan || org.plan.features.includes(feature);
}

/** A plan limit, or null when unlimited (or without billing). */
export function planLimit(
  org: CurrentOrg,
  name: keyof NonNullable<CurrentOrg["plan"]>["limits"],
): number | null {
  return org.plan?.limits[name] ?? null;
}

export const FEATURE_LABELS: Record<string, string> = {
  custom_templates: "Custom templates",
  webhooks: "Webhooks",
  auto_classify: "Automatic classification",
  byo_storage: "Your own storage bucket",
  byo_llm: "Your own LLM keys",
  priority_queue: "Priority processing",
  sso: "SAML single sign-on",
  scim: "SCIM provisioning",
  audit_export: "Audit log export",
  custom_roles: "Custom roles",
};
