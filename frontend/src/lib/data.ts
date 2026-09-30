import type { FieldDef, ItemDef, TemplateDefinition } from "@/api/client";

/** Extraction data as the internal API sends it: numbers are decimal strings (D-017). */
export type DataObject = Record<string, unknown>;
export type PathPart = string | number;

const NUMERIC = new Set(["number", "integer", "money"]);

export function isNumericType(type: string): boolean {
  return NUMERIC.has(type);
}

export function isObject(value: unknown): value is DataObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** `line_items[1].amount` — the path format of validation checks and missing_required. */
export function pathString(parts: readonly PathPart[]): string {
  let out = "";
  for (const part of parts) {
    if (typeof part === "number") {
      out += `[${part}]`;
    } else {
      out += out ? `.${part}` : part;
    }
  }
  return out;
}

export function fieldId(parts: readonly PathPart[]): string {
  return `field-${pathString(parts)}`;
}

export function getAt(data: unknown, parts: readonly PathPart[]): unknown {
  let current: unknown = data;
  for (const part of parts) {
    if (typeof part === "number") {
      current = Array.isArray(current) ? (current[part] as unknown) : undefined;
    } else {
      current = isObject(current) ? current[part] : undefined;
    }
  }
  return current;
}

/** A copy of `data` with `value` at `parts` (objects and arrays on the way are copied, never mutated). */
export function setAt(data: unknown, parts: readonly PathPart[], value: unknown): unknown {
  if (parts.length === 0) {
    return value;
  }
  const [head, ...rest] = parts as [PathPart, ...PathPart[]];
  if (typeof head === "number") {
    const list = Array.isArray(data) ? [...(data as unknown[])] : [];
    list[head] = setAt(list[head], rest, value);
    return list;
  }
  const object = isObject(data) ? { ...data } : {};
  object[head] = setAt(object[head], rest, value);
  return object;
}

/** An empty value of a field (a new line item gets every key, all null). */
export function emptyValue(field: FieldDef | ItemDef): unknown {
  if (field.type === "object" && field.fields) {
    return Object.fromEntries(field.fields.map((child) => [child.key, emptyValue(child)]));
  }
  if (field.type === "array") {
    return [];
  }
  return null;
}

/** Every leaf value by path (objects by key, arrays by index) — for the diff view. */
export function flatten(value: unknown, prefix: PathPart[] = [], out = new Map<string, string>()) {
  if (Array.isArray(value)) {
    if (value.length === 0 && prefix.length > 0) {
      out.set(pathString(prefix), "[]");
    }
    value.forEach((item, index) => flatten(item, [...prefix, index], out));
  } else if (isObject(value)) {
    for (const [key, item] of Object.entries(value)) {
      flatten(item, [...prefix, key], out);
    }
  } else if (prefix.length > 0) {
    out.set(pathString(prefix), leafText(value));
  }
  return out;
}

function leafText(value: unknown): string {
  if (value === null || value === undefined) {
    return "null";
  }
  return typeof value === "string" || typeof value === "number" || typeof value === "boolean"
    ? String(value)
    : JSON.stringify(value);
}

function numericKeys(fields: readonly FieldDef[] | null | undefined): Map<string, FieldDef> {
  return new Map((fields ?? []).map((field) => [field.key, field]));
}

function write(value: unknown, field: FieldDef | ItemDef | undefined, indent: string): string {
  const inner = `${indent}  `;
  if (value === null || value === undefined) {
    return "null";
  }
  if (Array.isArray(value)) {
    if (value.length === 0) {
      return "[]";
    }
    const item = field && "items" in field ? (field.items ?? undefined) : undefined;
    return `[\n${value.map((element) => inner + write(element, item, inner)).join(",\n")}\n${indent}]`;
  }
  if (isObject(value)) {
    const children = numericKeys(field?.fields);
    const entries = Object.entries(value);
    if (entries.length === 0) {
      return "{}";
    }
    const body = entries
      .map(
        ([key, element]) =>
          `${inner}${JSON.stringify(key)}: ${write(element, children.get(key), inner)}`,
      )
      .join(",\n");
    return `{\n${body}\n${indent}}`;
  }
  if (
    typeof value === "string" &&
    field &&
    isNumericType(field.type) &&
    /^-?\d+(\.\d+)?$/.test(value)
  ) {
    return value; // exact digits, unquoted — as the public API writes them
  }
  return JSON.stringify(value);
}

/** The data as JSON the way `/v1` returns it: numeric fields as numbers with their exact digits. */
export function toApiJson(
  definition: TemplateDefinition | null | undefined,
  data: unknown,
): string {
  return write(data, definition ? { type: "object", fields: definition.fields } : undefined, "");
}

/** Objects in definition order (JSONB doesn't keep key order); unknown keys last. */
export function inDefinitionOrder(fields: readonly FieldDef[], data: DataObject): DataObject {
  const known = fields.map((field) => field.key);
  const ordered: DataObject = {};
  for (const key of [...known, ...Object.keys(data).filter((key) => !known.includes(key))]) {
    if (key in data) {
      const field = fields.find((candidate) => candidate.key === key);
      const value: unknown = data[key];
      if (field?.fields && isObject(value)) {
        ordered[key] = inDefinitionOrder(field.fields, value);
      } else if (field?.items?.fields && Array.isArray(value)) {
        const itemFields = field.items.fields;
        ordered[key] = (value as unknown[]).map((item) =>
          isObject(item) ? inDefinitionOrder(itemFields, item) : item,
        );
      } else {
        ordered[key] = value;
      }
    }
  }
  return ordered;
}
