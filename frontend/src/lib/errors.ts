import { ApiError } from "@/api/client";

/** A message for the user; API errors already carry one (Appendix A.2 envelope). */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message;
  }
  return "Something went wrong. Check your connection and try again.";
}

export function errorCode(error: unknown): string | null {
  return error instanceof ApiError ? error.code : null;
}

/** The error's details beyond code and message (e.g. `pages_required` of a 402). */
export function errorDetails(error: unknown): Record<string, unknown> {
  return error instanceof ApiError ? error.details : {};
}
