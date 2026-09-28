/**
 * Email links carry their token in the URL fragment (`#token=…`), which browsers never send to the
 * server — tokens stay out of access logs and Referer headers (D-024).
 */
export function fragmentParam(
  name: string,
  hash: string = globalThis.location.hash,
): string | null {
  return new URLSearchParams(hash.replace(/^#/, "")).get(name);
}

/** A same-site path to continue to after signing in; anything else falls back to `/`. */
export function safeNext(value: unknown): string {
  if (
    typeof value !== "string" ||
    !value.startsWith("/") ||
    value.startsWith("//") ||
    value.includes("\\")
  ) {
    return "/";
  }
  return value;
}
