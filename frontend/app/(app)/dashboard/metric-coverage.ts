import type { CoverageInfo } from "@/shared/ui";

type Coverage = Pick<CoverageInfo, "is_exact" | "is_partial" | "coverage_ratio" | "missing_months">;

export function hasMetricCoverage(coverage: Coverage | undefined | null, fallback = false) {
  if (!coverage) return fallback;
  // A total assembled from daily reports can cover the entire range without
  // an exact snapshot or a partial-coverage warning.
  return coverage.is_exact || coverage.is_partial ||
    (coverage.coverage_ratio === 1 && coverage.missing_months?.length === 0);
}
