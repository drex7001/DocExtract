import type { CurrentOrg, Meta } from "@/api/client";
import { planAllows } from "@/lib/plan";

export type EnterpriseFeature = Meta["ee_features"][number];

/** Whether the instance provides an Enterprise feature (cloud mode, or a self-hosted licence). */
export function editionProvides(meta: Meta | undefined, feature: EnterpriseFeature): boolean {
  return meta?.ee_features.includes(feature) ?? false;
}

/** An Enterprise feature the instance provides and the organization's plan includes. */
export function enterpriseAllows(
  meta: Meta | undefined,
  org: CurrentOrg,
  feature: EnterpriseFeature,
): boolean {
  return editionProvides(meta, feature) && planAllows(org, feature);
}
