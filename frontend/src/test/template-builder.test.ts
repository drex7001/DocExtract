import { describe, expect, it } from "vitest";

import type { FieldDef } from "@/api/client";
import {
  addField,
  blankDefinition,
  changeType,
  cleanDefinition,
  countFields,
  fieldProblems,
  getField,
  keyFromName,
  moveField,
  newRule,
  pathOptions,
  problemField,
  removeField,
  ruleProblems,
  sameDefinition,
  updateField,
} from "@/lib/template-builder";

const fields: FieldDef[] = [
  { key: "number", type: "string", required: true },
  {
    key: "vendor",
    type: "object",
    required: false,
    fields: [
      { key: "name", type: "string", required: true },
      { key: "vat", type: "string", required: false },
    ],
  },
  {
    key: "lines",
    type: "array",
    required: false,
    items: {
      type: "object",
      fields: [
        { key: "description", type: "string", required: true },
        { key: "amount", type: "money", required: true },
      ],
    },
  },
  { key: "issued", type: "date", required: false },
  { key: "due", type: "date", required: false },
  { key: "total", type: "money", required: true },
];

describe("template builder helpers", () => {
  it("makes keys from names", () => {
    expect(keyFromName("Bill of Lading")).toBe("bill_of_lading");
    expect(keyFromName("  Façade — 2026 orders ")).toBe("facade_2026_orders");
    expect(keyFromName("2026 invoices")).toBe("invoices");
  });

  it("edits the field tree by index path, never mutating it", () => {
    const renamed = updateField(fields, [2, 1], (field) => ({ ...field, key: "line_total" }));
    expect(getField(renamed, [2, 1])?.key).toBe("line_total");
    expect(getField(fields, [2, 1])?.key).toBe("amount");
    const added = addField(fields, [1]);
    expect(getField(added, [1, 2])).toEqual({ key: "new_field", type: "string", required: false });
    expect(getField(addField(added, [1]), [1, 3])?.key).toBe("new_field_2");
    expect(
      removeField(fields, [1, 0])
        .at(1)
        ?.fields?.map((field) => field.key),
    ).toEqual(["vat"]);
    expect(
      moveField(fields, [0], 1)
        .map((field) => field.key)
        .slice(0, 2),
    ).toEqual(["vendor", "number"]);
    expect(moveField(fields, [0], -1)).toEqual(fields);
    expect(countFields(fields)).toBe(10);
  });

  it("changes field types with the parts each type needs", () => {
    const text: FieldDef = { key: "kind", type: "string", required: true, description: "Kind" };
    expect(changeType(text, "enum")).toEqual({
      key: "kind",
      type: "enum",
      required: true,
      description: "Kind",
      values: ["option_a", "option_b"],
    });
    expect(changeType(text, "array").items?.type).toBe("object");
    const group = changeType(text, "object");
    expect(group.fields?.length).toBe(1);
    // A group's sub-fields survive becoming a list of rows, and back.
    const vendor = fields[1] as FieldDef;
    const list = changeType(vendor, "array");
    expect(list.items?.fields?.map((field) => field.key)).toEqual(["name", "vat"]);
    expect(changeType(list, "object").fields?.map((field) => field.key)).toEqual(["name", "vat"]);
  });

  it("lists the paths rules can name and starts rules with fitting fields", () => {
    const options = pathOptions(fields);
    expect(options.map((option) => option.path)).toEqual([
      "number",
      "vendor",
      "vendor.name",
      "vendor.vat",
      "lines",
      "issued",
      "due",
      "total",
    ]);
    const definition = { ...blankDefinition("Test", "test"), fields };
    expect(newRule("sum_equals", definition)).toMatchObject({
      id: "sum_equals",
      array: "lines",
      item_field: "amount",
      target: "total",
      tolerance: "0.01",
    });
    expect(newRule("date_order", definition)).toMatchObject({ earlier: "issued", later: "due" });
    expect(newRule("regex", { ...definition, rules: [newRule("regex", definition)] }).id).toBe(
      "regex_2",
    );
  });

  it("maps server problems to fields and rules", () => {
    expect(problemField("fields[2].items.fields[0].key")).toEqual([2, 0]);
    expect(problemField("fields[1].fields[1]")).toEqual([1, 1]);
    expect(problemField("rules[0].target")).toBeNull();
    const rules = [newRule("regex", { ...blankDefinition("T", "t"), fields })];
    const problems = [
      { path: "fields[1].fields[0].key", message: "bad key" },
      { path: "rules[0].pattern", message: "not RE2" },
      { path: "", message: "rule regex: no field 'x'" },
      { path: "", message: "duplicate rule ids: a" },
    ];
    expect(fieldProblems(problems)).toEqual(new Map([["1.0", ["bad key"]]]));
    expect(ruleProblems(problems, rules)).toEqual(
      new Map([[0, ["not RE2", "rule regex: no field 'x'"]]]),
    );
  });

  it("compares definitions by meaning", () => {
    const clean = cleanDefinition({
      name: "T",
      document_type: "t",
      description: null,
      fields: [{ key: "a", type: "string", required: false, values: null }],
    });
    expect(clean.rules).toEqual([]);
    expect(clean.review_policy.require_review_on).toEqual(["validation_error", "missing_required"]);
    const reordered = {
      ...clean,
      fields: [{ required: false, type: "string" as const, key: "a", description: "" }],
    };
    expect(sameDefinition(clean, reordered)).toBe(true);
    expect(sameDefinition(clean, { ...clean, name: "U" })).toBe(false);
  });
});
