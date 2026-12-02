/**
 * Legacy 1C exports send clinic wall time without an offset. The backend has
 * historically persisted those values as UTC. Render those historical 1C
 * fields in UTC to preserve their original clock time, irrespective of the
 * viewer's timezone. Do not use for normal UTC call or message timestamps.
 */
export function formatOneCWallTime(value: unknown): string {
  if (typeof value !== "string") return "Не передана из 1С";
  // An offset-free value is also a 1C wall clock value, not browser-local time.
  const iso = /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?$/.test(value)
    ? `${value}Z`
    : value;
  const parsed = new Date(iso);
  return Number.isNaN(parsed.getTime())
    ? "Не передана из 1С"
    : parsed.toLocaleString("ru-RU", { timeZone: "UTC" });
}
