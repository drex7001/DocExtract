import createClient, { type Middleware } from "openapi-fetch";

import type { components, paths } from "./schema";

export type Meta = components["schemas"]["MetaResponse"];
export type User = components["schemas"]["UserOut"];
export type SessionState = components["schemas"]["SessionState"];
export type Org = components["schemas"]["OrgOut"];
export type CurrentOrg = components["schemas"]["CurrentOrgOut"];
export type Role = components["schemas"]["Role"];

type Schemas = components["schemas"];
export type DocumentSummary = Schemas["DocumentSummary"];
export type DocumentDetail = Schemas["DocumentDetail"];
export type DocumentStatus = DocumentSummary["status"];
export type ResultOut = Schemas["ResultOut"];
export type ValidationOut = Schemas["ValidationOut"];
export type CheckOut = Schemas["CheckOut"];
export type ActivityEvent = Schemas["ActivityEvent"];
export type DocumentFiles = Schemas["DocumentFiles"];
export type TemplateDefinition = Schemas["TemplateDefinition"];
export type FieldDef = Schemas["FieldDef"];
export type ItemDef = Schemas["ItemDef"];
export type TemplateSummary = Schemas["TemplateSummaryOut"];
export type LibraryTemplate = Schemas["LibraryTemplate"];
export type LibraryTemplateDetail = Schemas["LibraryTemplateDetail"];
export type PublishedTemplateVersion = Schemas["PublishedTemplateVersion"];
export type TemplateProblem = Schemas["TemplateProblem"];
export type TemplateCompileResult = Schemas["TemplateCompileResult"];
export type TemplateTestRun = Schemas["TemplateTestRun"];
export type Overview = Schemas["Overview"];
export type OrgSettings = Schemas["OrgSettingsOut"];
export type ApiKey = Schemas["ApiKeyOut"];
export type WebhookEndpoint = Schemas["WebhookEndpointOut"];
export type WebhookDelivery = Schemas["WebhookDeliveryOut"];
export type Member = Schemas["MemberOut"];
export type Invitation = Schemas["InvitationOut"];
export type AuditEntry = Schemas["AuditEntryOut"];
export type Billing = Schemas["BillingOut"];
export type BillingPlan = Schemas["PlanOut"];
export type CreditLot = Schemas["LotOut"];
export type LedgerEntry = Schemas["LedgerEntryOut"];
export type Quality = Schemas["Quality"];
export type UsageReport = Schemas["UsageReport"];
export type AdminBusiness = Schemas["Business"];
export type AdminOperations = Schemas["Operations"];
export type AdminOrgRow = Schemas["OrgRow"];
export type AdminOrgDetail = Schemas["OrgDetail"];
export type OperatorAction = Schemas["OperatorAction"];
export type Roles = Schemas["RolesOut"];
export type Permission = Schemas["Permission"];
export type CustomRole = Schemas["CustomRoleOut"];
export type SecuritySettings = Schemas["SecuritySettingsOut"];
export type Storage = Schemas["StorageOut"];
export type LlmKeys = Schemas["LlmKeysOut"];
export type Sso = Schemas["SsoOut"];
export type Domain = Schemas["DomainOut"];
export type Scim = Schemas["ScimOut"];
export type NewScimToken = Schemas["NewScimToken"];
export type Licence = Schemas["LicenceOut"];
export type BillingAddon = Schemas["AddonOut"];

export const CSRF_COOKIE = "__Host-dx_csrf";
export const ORG_HEADER = "X-DocExtract-Org";
const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

let lastKnownCsrfToken: string | null = null;

/** Remember the token from a session response (used if the cookie can't be read). */
export function rememberCsrfToken(token: string) {
  lastKnownCsrfToken = token;
}

export function readCookie(name: string): string | null {
  for (const part of document.cookie.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) {
      return decodeURIComponent(rest.join("="));
    }
  }
  return null;
}

/**
 * CSRF (ARCHITECTURE.md §6.1): every state-changing internal call echoes the `__Host-dx_csrf`
 * cookie in `X-CSRF-Token`. The server binds it to the session, so it rotates on sign-in.
 */
export const csrfMiddleware: Middleware = {
  onRequest({ request }) {
    if (UNSAFE_METHODS.has(request.method)) {
      const token = readCookie(CSRF_COOKIE) ?? lastKnownCsrfToken;
      if (token) {
        request.headers.set("X-CSRF-Token", token);
      }
    }
    return request;
  },
};

/**
 * Typed client for the internal dashboard API, generated from openapi/internal.json (`npm run
 * gen:api`). Never hand-write API payload types. Same origin in production; Vite proxies in dev.
 */
export const api = createClient<paths>({
  baseUrl: globalThis.location.origin,
  // Resolve fetch at call time so tests can stub it.
  fetch: (request) => globalThis.fetch(request),
  credentials: "same-origin",
});
api.use(csrfMiddleware);

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
  }
}

interface ErrorEnvelope {
  error?: { code?: string; message?: string } & Record<string, unknown>;
}

/** Unwrap an openapi-fetch result, turning the Appendix A.2 error envelope into an ApiError. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.data !== undefined) {
    return result.data;
  }
  const envelope = (result.error ?? {}) as ErrorEnvelope;
  const { code, message, ...details } = envelope.error ?? {};
  throw new ApiError(
    result.response.status,
    code ?? "internal_error",
    message ?? `Request failed with status ${result.response.status}`,
    details,
  );
}

/** The `X-DocExtract-Org` header for org-scoped internal routes (D-013). */
export function orgHeader(slug: string) {
  return { header: { [ORG_HEADER]: slug } };
}
