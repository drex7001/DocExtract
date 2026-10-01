const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const dateOnly = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const shortDay = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
  timeZone: "UTC",
});
const utcDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });

export function formatDateTime(iso: string | null | undefined): string {
  return iso ? dateTime.format(new Date(iso)) : "—";
}

export function formatDate(iso: string | null | undefined): string {
  return iso ? dateOnly.format(new Date(iso)) : "—";
}

/** A period `[start, end)` of UTC days, e.g. a billing month: "Sep 1, 2026 – Sep 30, 2026". */
export function formatPeriod(start: string, end: string): string {
  const last = new Date(new Date(end).getTime() - 1);
  return `${utcDate.format(new Date(start))} – ${utcDate.format(last)}`;
}

/** "1 page", "3 pages". */
export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** A UTC calendar day (`2026-09-30`) for chart axes. */
export function formatDay(day: string): string {
  return shortDay.format(new Date(`${day}T00:00:00Z`));
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** A share of counts (never money) as a percentage with one decimal, or "—" when there is no total. */
export function formatShare(part: number, total: number): string {
  if (total <= 0) {
    return "—";
  }
  return `${(Math.round((part * 1000) / total) / 10).toFixed(1)} %`;
}

/**
 * Thousands separators for a decimal string, without converting it to a number: money arrives as a
 * decimal string (D-017) and must keep its digits (`"1234567.50"` → `"1,234,567.50"`).
 */
export function groupDigits(decimal: string): string {
  const match = /^(-?)(\d+)(\.\d+)?$/.exec(decimal);
  if (!match) {
    return decimal;
  }
  const [, sign = "", whole = "", fraction = ""] = match;
  return `${sign}${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}${fraction}`;
}

/** A field key as a label: `invoice_number` → "Invoice number". */
export function humanize(key: string): string {
  const words = key.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** A USD price from a decimal string, without converting it to a number: `"2990.00"` → `"$2,990"`. */
export function formatUsd(decimal: string): string {
  const trimmed = decimal.endsWith(".00") ? decimal.slice(0, -3) : decimal;
  return `$${groupDigits(trimmed)}`;
}

/** A page count with thousands separators: 25000 → "25,000". */
export function formatCount(count: number): string {
  return count.toLocaleString("en-US");
}

/**
 * A processing-time percentile from the overview (the upper bound of a histogram bucket, in seconds):
 * "≤ 4 s", "≤ 2 min"; null with runs means slower than an hour; no runs: "—".
 */
export function formatSeconds(bound: number | null, runs: number): string {
  if (runs === 0) {
    return "—";
  }
  if (bound === null) {
    return "> 1 h";
  }
  return bound < 120 ? `≤ ${bound} s` : `≤ ${Math.round(bound / 60)} min`;
}

/**
 * A decimal-string amount of dollars cut to at most `places` decimals (display only, never through `number`):
 * `"12.004500"` → `"$12.0045"`, `"19.00"` → `"$19"`.
 */
export function formatUsdAmount(decimal: string, places = 4): string {
  const [whole = "0", fraction = ""] = decimal.split(".");
  const cut = fraction.slice(0, places).replace(/0+$/, "");
  return formatUsd(cut ? `${whole}.${cut.padEnd(2, "0")}` : whole);
}

/** A ratio as a percentage (ratios are not money; `"0.6316"` → "63.2 %"); null → "—". */
export function formatRatio(ratio: string | number | null | undefined): string {
  if (ratio === null || ratio === undefined) {
    return "—";
  }
  return `${(Math.round(Number(ratio) * 1000) / 10).toFixed(1)} %`;
}
