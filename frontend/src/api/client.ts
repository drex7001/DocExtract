import createClient from "openapi-fetch";

import type { components, paths } from "./schema";

export type Meta = components["schemas"]["MetaResponse"];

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

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

interface ErrorEnvelope {
  error?: { code?: string; message?: string };
}

/** Unwrap an openapi-fetch result, turning the Appendix A.2 error envelope into an ApiError. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.data !== undefined) {
    return result.data;
  }
  const envelope = (result.error ?? {}) as ErrorEnvelope;
  throw new ApiError(
    result.response.status,
    envelope.error?.code ?? "internal_error",
    envelope.error?.message ?? `Request failed with status ${result.response.status}`,
  );
}
