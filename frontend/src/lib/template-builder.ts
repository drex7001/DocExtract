import type { FieldDef, ItemDef, LibraryTemplate, TemplateDefinition } from "@/api/client";

/**
 * Pure helpers of the templates builder (Appendix B): editing the field tree by index path, listing
 * the paths rules can point at, new rules with sensible defaults, and mapping the server's problems
 * (`fields[2].items.fields[0].key`, `rules[1].pattern`) back to the field or rule they belong to.
 * Validation itself stays on the server (§11): `POST /org/templates/compile`.
 */

export type Rule = NonNullable<TemplateDefinition["rules"]>[number];
export type RuleType = Rule["type"];
export type FieldType = FieldDef["type"];
export type ReviewTrigger = NonNullable<
  NonNullable<TemplateDefinition["review_policy"]>["require_review_on"]
>[number];

/** A definition with its defaults spelled out: what the builder edits. */
export type Definition = TemplateDefinition & {
  rules: Rule[];
  review_policy: { require_review_on: ReviewTrigger[] };
};

const DEFAULT_REVIEW: ReviewTrigger[] = ["validation_error", "missing_required"];

/** Index path through the field tree: object fields and array-of-object items have children. */
export type FieldPath = number[];

export const MAX_FIELDS = 80;
export const MAX_DEPTH = 3;
export const MAX_DESCRIPTION = 300;
export const MAX_INSTRUCTIONS = 2000;
const KEY_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;

export const FIELD_TYPES: { value: FieldType; label: string }[] = [
  { value: "string", label: "Text" },
  { value: "number", label: "Number" },
  { value: "integer", label: "Integer" },
  { value: "money", label: "Money" },
  { value: "date", label: "Date" },
  { value: "datetime", label: "Date and time" },
  { value: "currency", label: "Currency code" },
  { value: "boolean", label: "Yes / no" },
  { value: "enum", label: "One of a list" },
  { value: "object", label: "Group (object)" },
  { value: "array", label: "List (array)" },
];

export const RULE_TYPES: { value: RuleType; label: string; help: string }[] = [
  {
    value: "sum_equals",
    label: "Sum of a list column",
    help: "The values of one column of a list add up to a field (line amounts = subtotal).",
  },
  {
    value: "add_equals",
    label: "Fields add up",
    help: "Fields add up to another; a minus sign subtracts (subtotal − discount + tax = total).",
  },
  {
    value: "multiply_equals",
    label: "Product",
    help: "Factors multiply to a target, per row of a list (quantity × unit price = amount).",
  },
  { value: "date_order", label: "Date order", help: "One date is not after another." },
  {
    value: "regex",
    label: "Pattern",
    help: "A text field matches a regular expression (RE2 syntax).",
  },
  { value: "range", label: "Range", help: "A number lies between a minimum and a maximum." },
  {
    value: "required_if",
    label: "Required if",
    help: "A field must be present when another one is (optionally: has a given value).",
  },
  {
    value: "one_of_present",
    label: "One of present",
    help: "At least one of the fields is present.",
  },
  {
    value: "iso_currency",
    label: "ISO currency",
    help: "A text field is an ISO 4217 currency code.",
  },
];

export const REVIEW_TRIGGERS: { value: ReviewTrigger; label: string }[] = [
  { value: "validation_error", label: "An error rule fails" },
  { value: "validation_warning", label: "A warning rule fails" },
  { value: "missing_required", label: "A required field is missing" },
];

const NUMERIC = new Set<string>(["number", "integer", "money"]);
const DATES = new Set<string>(["date", "datetime"]);
const TEXT = new Set<string>(["string", "currency", "enum", "date", "datetime"]);
const SCALAR = new Set<string>([
  "string",
  "number",
  "integer",
  "money",
  "date",
  "datetime",
  "currency",
  "boolean",
  "enum",
]);

// ---- keys ---------------------------------------------------------------------------------------------

/** A template or field key from a name: `Bill of lading` → `bill_of_lading`. */
export function keyFromName(name: string): string {
  const key = name
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .replace(/^[^a-z]+/, "")
    .slice(0, 64)
    .replace(/_+$/, "");
  return key;
}

export function isValidKey(key: string): boolean {
  return KEY_PATTERN.test(key);
}

function uniqueKey(base: string, taken: Iterable<string>): string {
  const used = new Set(taken);
  if (!used.has(base)) {
    return base;
  }
  for (let n = 2; ; n += 1) {
    const candidate = `${base}_${n}`;
    if (!used.has(candidate)) {
      return candidate;
    }
  }
}

/** Where a new template starts: blank, or a copy (`builtin:invoice`, `org:bill_of_lading`). */
export type StartFrom = "blank" | `builtin:${string}` | `org:${string}`;

export function startFromOf(template: Pick<LibraryTemplate, "key" | "built_in">): StartFrom {
  return template.built_in ? `builtin:${template.key}` : `org:${template.key}`;
}

// ---- definitions --------------------------------------------------------------------------------------

/** The first draft of a template started from scratch. */
export function blankDefinition(name: string, key: string): Definition {
  return {
    name,
    document_type: key,
    fields: [
      {
        key: "document_number",
        type: "string",
        description: "Document number as printed.",
        required: true,
      },
    ],
    rules: [],
    review_policy: { require_review_on: ["validation_error", "missing_required"] },
  };
}

/** A copy without the empty optional parts the API may echo back (`values: null`, …), defaults filled. */
export function cleanDefinition(definition: TemplateDefinition): Definition {
  const copy = JSON.parse(
    JSON.stringify(definition, (_key, value: unknown) => (value === null ? undefined : value)),
  ) as TemplateDefinition;
  return {
    ...copy,
    rules: copy.rules ?? [],
    review_policy: { require_review_on: copy.review_policy?.require_review_on ?? DEFAULT_REVIEW },
  };
}

export function countFields(fields: readonly FieldDef[]): number {
  return fields.reduce((total, field) => total + 1 + countFields(childrenOf(field) ?? []), 0);
}

// ---- the field tree -----------------------------------------------------------------------------------

/** The children of a field: an object's fields, or the item fields of an array of objects. */
export function childrenOf(field: FieldDef): FieldDef[] | null {
  if (field.type === "object") {
    return field.fields ?? [];
  }
  if (field.type === "array" && field.items?.type === "object") {
    return field.items.fields ?? [];
  }
  return null;
}

function withChildren(field: FieldDef, children: FieldDef[]): FieldDef {
  if (field.type === "object") {
    return { ...field, fields: children };
  }
  if (field.type === "array" && field.items) {
    return { ...field, items: { ...field.items, fields: children } };
  }
  return field;
}

export function getField(fields: readonly FieldDef[], path: FieldPath): FieldDef | undefined {
  const [head, ...rest] = path;
  const field = head === undefined ? undefined : fields[head];
  if (!field || rest.length === 0) {
    return field;
  }
  return getField(childrenOf(field) ?? [], rest);
}

/** Apply `change` to the sibling list that holds `path`'s last index (the root list for `[i]`). */
function updateSiblings(
  fields: readonly FieldDef[],
  parent: FieldPath,
  change: (siblings: FieldDef[]) => FieldDef[],
): FieldDef[] {
  if (parent.length === 0) {
    return change([...fields]);
  }
  const [head, ...rest] = parent as [number, ...number[]];
  return fields.map((field, index) =>
    index === head
      ? withChildren(field, updateSiblings(childrenOf(field) ?? [], rest, change))
      : field,
  );
}

export function updateField(
  fields: readonly FieldDef[],
  path: FieldPath,
  change: (field: FieldDef) => FieldDef,
): FieldDef[] {
  const index = path[path.length - 1];
  return updateSiblings(fields, path.slice(0, -1), (siblings) =>
    siblings.map((field, position) => (position === index ? change(field) : field)),
  );
}

export function removeField(fields: readonly FieldDef[], path: FieldPath): FieldDef[] {
  const index = path[path.length - 1];
  return updateSiblings(fields, path.slice(0, -1), (siblings) =>
    siblings.filter((_, position) => position !== index),
  );
}

export function moveField(fields: readonly FieldDef[], path: FieldPath, delta: -1 | 1): FieldDef[] {
  const index = path[path.length - 1] ?? 0;
  return updateSiblings(fields, path.slice(0, -1), (siblings) => {
    const target = index + delta;
    if (target < 0 || target >= siblings.length) {
      return siblings;
    }
    const next = [...siblings];
    const [moved] = next.splice(index, 1);
    if (moved) {
      next.splice(target, 0, moved);
    }
    return next;
  });
}

/** Append a new text field to the list at `parent` (`[]`: the top level); returns the new tree. */
export function addField(fields: readonly FieldDef[], parent: FieldPath): FieldDef[] {
  return updateSiblings(fields, parent, (siblings) => [
    ...siblings,
    {
      key: uniqueKey(
        "new_field",
        siblings.map((field) => field.key),
      ),
      type: "string",
      required: false,
    },
  ]);
}

/** A field turned into another type, gaining or losing enum values, sub-fields and list items. */
export function changeType(field: FieldDef, type: FieldType): FieldDef {
  const next: FieldDef = { key: field.key, type, required: field.required };
  if (field.description) {
    next.description = field.description;
  }
  if (type === "enum") {
    next.values = field.values?.length ? field.values : ["option_a", "option_b"];
  }
  if (type === "object") {
    next.fields = childrenOf(field) ?? [{ key: "name", type: "string", required: false }];
  }
  if (type === "array") {
    const children = childrenOf(field);
    next.items = {
      type: "object",
      fields: children ?? [{ key: "description", type: "string", required: false }],
    };
  }
  return next;
}

/** The element of a list turned into another type (objects get one sub-field to start with). */
export function changeItemType(items: ItemDef, type: FieldType): ItemDef {
  const next: ItemDef = { type };
  if (type === "object") {
    next.fields = items.fields?.length
      ? items.fields
      : [{ key: "description", type: "string", required: false }];
  }
  if (type === "enum") {
    next.values = items.values?.length ? items.values : ["option_a", "option_b"];
  }
  return next;
}

/** Enum values from a textarea: one per line, trimmed, blank lines dropped. */
export function parseValues(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line !== "");
}

// ---- paths for rules ----------------------------------------------------------------------------------

export interface PathOption {
  path: string; // dotted, through objects only (rules can't point inside arrays except array rules)
  type: FieldType;
  itemFields: FieldDef[] | null; // for arrays of objects: the row fields
}

/** Every field a rule can name: dotted paths through objects; arrays as a whole. */
export function pathOptions(fields: readonly FieldDef[], prefix = ""): PathOption[] {
  return fields.flatMap((field) => {
    const path = `${prefix}${field.key}`;
    const own: PathOption = {
      path,
      type: field.type,
      itemFields:
        field.type === "array" && field.items?.type === "object"
          ? (field.items.fields ?? [])
          : null,
    };
    return field.type === "object" ? [own, ...pathOptions(field.fields ?? [], `${path}.`)] : [own];
  });
}

export const isNumeric = (option: { type: string }) => NUMERIC.has(option.type);
export const isDate = (option: { type: string }) => DATES.has(option.type);
export const isText = (option: { type: string }) => TEXT.has(option.type);
export const isScalar = (option: { type: string }) => SCALAR.has(option.type);
export const isCurrencyText = (option: { type: string }) =>
  option.type === "string" || option.type === "currency";
export const isObjectArray = (option: PathOption) => option.itemFields !== null;

function first(options: PathOption[], accept: (option: PathOption) => boolean, skip = 0): string {
  return options.filter(accept)[skip]?.path ?? "";
}

/** A new rule of `type`, its fields picked from the definition where possible. */
export function newRule(type: RuleType, definition: Definition): Rule {
  const options = pathOptions(definition.fields);
  const id = uniqueKey(
    type,
    definition.rules.map((rule) => rule.id),
  );
  const base = { id, severity: "error" as const };
  switch (type) {
    case "sum_equals": {
      const array = options.find(isObjectArray);
      const column = array?.itemFields?.find((field) => NUMERIC.has(field.type));
      return {
        ...base,
        type,
        array: array?.path ?? "",
        item_field: column?.key ?? "",
        target: first(options, isNumeric),
        tolerance: "0.01",
      };
    }
    case "add_equals":
      return {
        ...base,
        type,
        operands: [first(options, isNumeric), first(options, isNumeric, 1)].filter(Boolean),
        target: first(options, isNumeric, 2),
        tolerance: "0.01",
      };
    case "multiply_equals": {
      const array = options.find(isObjectArray);
      const numeric = (array?.itemFields ?? []).filter((field) => NUMERIC.has(field.type));
      return {
        ...base,
        type,
        array: array?.path ?? null,
        factors: numeric.slice(0, 2).map((field) => field.key),
        target: numeric[2]?.key ?? "",
        tolerance: "0.01",
      };
    }
    case "date_order":
      return {
        ...base,
        type,
        earlier: first(options, isDate),
        later: first(options, isDate, 1),
        allow_equal: true,
      };
    case "regex":
      return { ...base, type, field: first(options, isText), pattern: "^[A-Z0-9-]+$" };
    case "range":
      return { ...base, type, field: first(options, isNumeric), min: "0", max: null };
    case "required_if":
      return {
        ...base,
        type,
        field: first(options, isScalar),
        if_field: first(options, isScalar, 1),
        if_equals: null,
      };
    case "one_of_present":
      return { ...base, type, fields: [first(options, isScalar), first(options, isScalar, 1)] };
    case "iso_currency":
      return { ...base, type, field: first(options, isCurrencyText) };
  }
}

// ---- problems -----------------------------------------------------------------------------------------

export interface Problem {
  path: string;
  message: string;
}

/** The field a problem path points into (`fields[2].items.fields[0].key` → [2, 0]), if any. */
export function problemField(path: string): FieldPath | null {
  if (!path.startsWith("fields[")) {
    return null;
  }
  const indexes: number[] = [];
  const pattern = /(?:^|\.)(?:items\.)?fields\[(\d+)\]/g;
  let match: RegExpExecArray | null;
  let consumed = 0;
  while ((match = pattern.exec(path)) !== null && match.index === consumed) {
    indexes.push(Number(match[1]));
    consumed = pattern.lastIndex;
  }
  return indexes.length ? indexes : null;
}

/** The rule a problem belongs to: `rules[1].pattern` → 1; `rule sum: no field 'x'` → the rule `sum`. */
export function problemRule(problem: Problem, rules: readonly Rule[]): number | null {
  const indexed = /^rules\[(\d+)\]/.exec(problem.path);
  if (indexed) {
    return Number(indexed[1]);
  }
  const named = /^rule ([a-z][a-z0-9_]*):/.exec(problem.message);
  if (problem.path === "" && named) {
    const index = rules.findIndex((rule) => rule.id === named[1]);
    return index >= 0 ? index : null;
  }
  return null;
}

/** Problems keyed by field path (`2.0`) for the field tree. */
export function fieldProblems(problems: readonly Problem[]): Map<string, string[]> {
  const map = new Map<string, string[]>();
  for (const problem of problems) {
    const path = problemField(problem.path);
    if (path) {
      const key = path.join(".");
      map.set(key, [...(map.get(key) ?? []), problem.message]);
    }
  }
  return map;
}

/** Problems by rule index for the rule editor. */
export function ruleProblems(
  problems: readonly Problem[],
  rules: readonly Rule[],
): Map<number, string[]> {
  const map = new Map<number, string[]>();
  for (const problem of problems) {
    const index = problemRule(problem, rules);
    if (index !== null) {
      map.set(index, [...(map.get(index) ?? []), problem.message]);
    }
  }
  return map;
}

// ---- comparing definitions ----------------------------------------------------------------------------

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(canonical);
  }
  if (typeof value === "object" && value !== null) {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([, item]) => item !== null && item !== undefined && item !== "")
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, item]) => [key, canonical(item)]),
    );
  }
  return value;
}

/** Whether two definitions say the same thing (key order, nulls and empty strings don't count). */
export function sameDefinition(a: TemplateDefinition, b: TemplateDefinition): boolean {
  return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
}
