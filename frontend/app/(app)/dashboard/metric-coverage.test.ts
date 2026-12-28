import { expect, it } from "vitest";
import { hasMetricCoverage } from "./metric-coverage";

const daily = { is_exact: false, is_partial: false, coverage_ratio: 1, missing_months: [] };

it("shows a full week assembled from daily reports, including a zero total", () => {
  expect(hasMetricCoverage(daily, false)).toBe(true);
});
it("keeps exact and partial reports visible", () => {
  expect(hasMetricCoverage({ ...daily, is_exact: true })).toBe(true);
  expect(hasMetricCoverage({ ...daily, is_partial: true, coverage_ratio: 0.5 })).toBe(true);
});
it("does not treat missing coverage or rounded incomplete coverage as complete", () => {
  expect(hasMetricCoverage({ ...daily, coverage_ratio: 0 }, true)).toBe(false);
  expect(hasMetricCoverage({ ...daily, missing_months: ["2026-12"] })).toBe(false);
});
it("uses legacy availability only when coverage metadata is absent", () => {
  expect(hasMetricCoverage(undefined, true)).toBe(true);
  expect(hasMetricCoverage(null)).toBe(false);
});
