import {describe, expect, it} from "vitest";
import {connectionLabel, connectionTone, lastHeartbeat, ClinicAgentStatus} from "./clinic-agent-status";

const status: ClinicAgentStatus = {
  agents: [{hostname: "clinic-pc", version: "1", last_seen_at: "2026-12-25T06:00:00+05:00", seconds_since_seen: 10, state: "online", jobs_done: 4, last_error: null}],
  overall: "online", queued: 2, claimed: 1, done_today: 4, failed_today: 0, oldest_queued_minutes: 3,
};

describe("clinic agent status", () => {
  it("maps API state to human status", () => {
    expect(connectionLabel(status, false)).toBe("Подключён");
    expect(connectionTone(status)).toBe("good");
    expect(connectionLabel({...status, overall: "stale"}, false)).toBe("Связь нестабильна");
    expect(connectionLabel(undefined, true)).toBe("Не удалось проверить связь");
  });

  it("uses the API heartbeat timestamp", () => {
    expect(lastHeartbeat(status)).toContain("25.12.2026");
  });
});
