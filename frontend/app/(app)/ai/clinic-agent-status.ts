export type ClinicAgent = {
  hostname: string;
  version: string | null;
  last_seen_at: string;
  seconds_since_seen: number;
  state: "online" | "stale" | "offline";
  jobs_done: number;
  last_error: string | null;
};

export type ClinicAgentStatus = {
  agents: ClinicAgent[];
  overall: "online" | "stale" | "offline" | "never_connected";
  queued: number;
  claimed: number;
  done_today: number;
  failed_today: number;
  oldest_queued_minutes: number | null;
};

export function connectionLabel(status: ClinicAgentStatus | undefined, isError: boolean): string {
  if (isError) return "Не удалось проверить связь";
  if (!status) return "Проверяем связь…";
  if (status.overall === "online") return "Подключён";
  if (status.overall === "stale") return "Связь нестабильна";
  if (status.overall === "never_connected") return "Ещё не подключён";
  return "Нет связи";
}

export function connectionTone(status: ClinicAgentStatus | undefined): "good" | "warning" | "danger" | "muted" {
  if (!status) return "muted";
  if (status.overall === "online") return "good";
  if (status.overall === "stale") return "warning";
  return "danger";
}

export function lastHeartbeat(status: ClinicAgentStatus | undefined): string {
  const agent = status?.agents[0];
  if (!agent) return "Нет данных о подключении";
  return new Date(agent.last_seen_at).toLocaleString("ru-RU");
}
