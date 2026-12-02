import { describe, expect, it } from "vitest";
import { formatOneCWallTime } from "./one-c-time";

describe("legacy 1C appointment time", () => {
  it("renders the original 1C clock time rather than adding the viewer offset", () => {
    expect(formatOneCWallTime("2026-11-04T11:00:00+00:00")).toContain("11:00:00");
    expect(formatOneCWallTime("2026-11-04T11:00:00+00:00")).toContain("04.11.2026");
    expect(formatOneCWallTime("2026-11-04T11:00:00")).toContain("11:00:00");
  });

  it("handles an invalid or missing date", () => {
    expect(formatOneCWallTime(undefined)).toBe("Не передана из 1С");
    expect(formatOneCWallTime("not-a-date")).toBe("Не передана из 1С");
  });
});
