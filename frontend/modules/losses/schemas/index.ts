export type LossOpportunity = {
  id: string;
  branch_id: string | null;
  assigned_user_id: string | null;
  loss_type: string;
  severity: "critical" | "warning";
  status: "open" | "in_progress" | "booked" | "recovered" | "dismissed";
  title: string;
  description: string;
  recommended_action: string;
  entity_type: string | null;
  entity_id: string | null;
  estimated_amount: string;
  recovered_amount: string;
  currency: string;
  confidence: string;
  evidence: Record<string, unknown>;
  contact_phone: string | null;
  call_intelligence: {
    attempts: number;
    connected: boolean;
    last_call_at: string | null;
    last_outcome: string | null;
    analysis_result: string | null;
    signals: Record<string, unknown> | null;
  } | null;
  priority_score: number;
  priority_level: "critical" | "high" | "medium" | "low" | "excluded";
  priority_reasons: string[];
  amount_level: "confirmed" | "forecast" | "unknown";
  amount_range_low: string | null;
  amount_range_high: string | null;
  detected_at: string;
  last_detected_at: string;
};

export type LossMap = {
  summary: {
    estimated_total: string;
    recovered_total: string;
    open_count: number;
    in_progress_count: number;
    booked_count: number;
    recovered_count: number;
    critical_count: number;
    stage_counts: Record<string, number>;
    stage_amounts: Record<string, string>;
  };
  items: LossOpportunity[];
  total: number;
  generated_at: string;
};
