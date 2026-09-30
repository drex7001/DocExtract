import { describe, expect, it } from "vitest";

import { flatten, getAt, inDefinitionOrder, pathString, setAt, toApiJson } from "@/lib/data";
import { groupDigits, formatShare, humanize } from "@/lib/format";

import { definition, machineData } from "./fixtures";

describe("data helpers", () => {
  it("writes JSON as the public API does: numeric fields unquoted with their exact digits", () => {
    const json = toApiJson(definition, inDefinitionOrder(definition.fields, machineData));
    expect(json.indexOf('"invoice_number"')).toBeLessThan(json.indexOf('"total"'));
    expect(json).toContain('"total": 0');
    expect(json).toContain('"subtotal": 300.00');
    expect(json).toContain('"quantity": 2');
    expect(json).toContain('"invoice_date": "2026-09-12"');
    expect(json).toContain('"tax_id": null');
    expect(JSON.parse(json)).toMatchObject({ vendor: { name: "Sentinel Office Supply" } });
    // Something that isn't a clean decimal stays a string instead of producing invalid JSON.
    expect(toApiJson(definition, { total: "12,50" })).toContain('"total": "12,50"');
  });

  it("reads and writes values by path without mutating", () => {
    const data = { line_items: [{ amount: "1.00" }] };
    const next = setAt(data, ["line_items", 1, "amount"], "2.50") as typeof data;
    expect(data.line_items).toHaveLength(1);
    expect(getAt(next, ["line_items", 1, "amount"])).toBe("2.50");
    expect(pathString(["line_items", 1, "amount"])).toBe("line_items[1].amount");
    expect([...flatten(next).entries()]).toEqual([
      ["line_items[0].amount", "1.00"],
      ["line_items[1].amount", "2.50"],
    ]);
    expect(flatten({ tags: [] }).get("tags")).toBe("[]");
  });

  it("formats without turning money into floats", () => {
    expect(groupDigits("1234567.50")).toBe("1,234,567.50");
    expect(groupDigits("-1000")).toBe("-1,000");
    expect(groupDigits("12345678901234567890.10")).toBe("12,345,678,901,234,567,890.10");
    expect(groupDigits("n/a")).toBe("n/a");
    expect(formatShare(31, 40)).toBe("77.5 %");
    expect(formatShare(1, 0)).toBe("—");
    expect(humanize("invoice_number")).toBe("Invoice number");
  });
});
