import { describe, expect, it } from "vitest";

import { ApiError, unwrap } from "@/api/client";
import { cn } from "@/lib/utils";

describe("cn", () => {
  it("merges conditional classes and resolves Tailwind conflicts", () => {
    const classes = (hidden: boolean) => cn("px-2 py-1", hidden && "hidden", "px-4");
    expect(classes(false)).toBe("py-1 px-4");
    expect(classes(true)).toBe("py-1 hidden px-4");
  });
});

describe("unwrap", () => {
  it("returns data on success", () => {
    expect(unwrap({ data: { ok: true }, response: new Response(null, { status: 200 }) })).toEqual({
      ok: true,
    });
  });

  it("turns the error envelope into an ApiError", () => {
    const call = () =>
      unwrap({
        error: { error: { code: "not_found", message: "Not found." } },
        response: new Response(null, { status: 404 }),
      });
    expect(call).toThrow(ApiError);
    expect(call).toThrow("Not found.");
    try {
      call();
    } catch (error) {
      expect(error).toMatchObject({ status: 404, code: "not_found" });
    }
  });
});
