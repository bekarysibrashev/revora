"use client";

import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { api } from "@/shared/api-client";
import {
  DataState,
  DateFilters,
  Metric,
  PageHeader,
  queryString,
  useFilters,
} from "@/shared/ui";

type Overview = {
  total_spend: string;
  total_attributed_revenue: string;
  roas: string | null;
  currency: string | null;
  sources: {
    source: string;
    spend: string;
    spend_currency: string | null;
    attributed_revenue: string;
    revenue_currency: string | null;
    roas: string | null;
  }[];
  data_as_of: string | null;
};

type MetaStatus = {
  accounts: {
    external_account_id: string;
    name: string;
    account_status: number;
    currency: string;
    timezone_name: string;
    last_error: string | null;
    last_synced_at: string | null;
  }[];
};

type MetaFunnel = {
  definition: string;
  id_contract: string;
  campaigns: {
    account_external_id: string;
    campaign_external_id: string;
    campaign_name: string;
    sample_lead_ids: string[];
    spend: string;
    spend_currency: string;
    meta_leads: number;
    matched_leads: number;
    booked_leads: number;
    visited_leads: number;
    paid_leads: number;
    linked_patient_payment: string | null;
    revenue_currency: string | null;
    cpl: string | null;
    cost_per_booking: string | null;
    cac: string | null;
    lead_to_booking: string | null;
    booking_to_visit: string | null;
    visit_to_payment: string | null;
    romi: string | null;
    campaign_effect_status: string;
    data_gap: string | null;
  }[];
};

type DataQuality = {
  datasets: { key: string; name: string; record_count: number; status: string; latest_at: string | null }[];
};

type TelegramEmployee = { id: string; display_name: string; is_active: boolean };
type TelegramTask = { id: string; title: string; status: "pending" | "accepted" | "completed" | "cancelled"; completion_note: string | null };
type TelegramTasks = { items: TelegramTask[]; total: number };

type MarketingTaskCard = {
  title: string;
  kind: "Проверка фактов" | "Гипотеза";
  goal: string;
  owner: string;
  due: string;
  action: string;
  evidence: string;
  blocker: string;
};

function campaignTasks(item: MetaFunnel["campaigns"][number]): MarketingTaskCard[] {
  const campaignId = item.campaign_external_id;
  const sample = item.sample_lead_ids[0];
  return [
    {
      title: "Стратегия: проверить главный разрыв",
      kind: "Гипотеза",
      goal: "Найти проверяемый способ улучшить слабый этап воронки",
      owner: "Маркетолог + руководитель продаж (назначить)",
      due: "2 рабочих дня после назначения",
      action: `Сверить десять обращений по Meta campaign_id ${campaignId} с продажами и предложить один тест для слабого этапа.`,
      evidence: `Факт за период: Meta ${item.meta_leads}, CRM ${item.matched_leads}, запись ${item.booked_leads}, визит ${item.visited_leads}, оплата ${item.paid_leads}. Результат задачи: список ID, причина разрыва и согласованный тест. ${sample ? `Пример Lead.id: ${sample}.` : "ID обращений пока нет."}`,
      blocker: item.data_gap || "Нужна сверка исходных записей; задача ещё не назначена.",
    },
    {
      title: "Проверить конкурентный оффер",
      kind: "Гипотеза",
      goal: "Найти проверяемое отличие предложения кампании",
      owner: "Маркетолог (назначить)",
      due: "5 рабочих дней после назначения",
      action: "Собрать три публичных предложения конкурентов с URL и датой; подготовить один вариант отличающегося оффера для согласования.",
      evidence: "Результат задачи: три источника и утверждённый бриф. Влияние на записи и оплаты пока не измерено.",
      blocker: "Источники конкурентов и новый оффер ещё не проверены.",
    },
    {
      title: "Подготовить контент-тест",
      kind: "Гипотеза",
      goal: "Проверить, улучшит ли сообщение следующий этап воронки",
      owner: "Контент-маркетолог (назначить)",
      due: "7 рабочих дней после назначения",
      action: `Подготовить два варианта объявления с меткой campaign_id ${campaignId} и критерием сравнения; передать на согласование.`,
      evidence: "Результат задачи: два макета и план измерения. Эффект появится только после согласованного запуска и проверки оплат.",
      blocker: "Публикация и изменение бюджета не разрешены; нужны пределы и согласование владельца.",
    },
  ];
}

type MetaOverview = {
  total_spend: string;
  currency: string | null;
  impressions: number;
  clicks: number;
  unique_clicks: number;
  link_clicks: number;
  outbound_clicks: number;
  landing_page_views: number;
  leads: number;
  purchases: number;
  conversations_started: number;
  messaging_connections: number;
  video_plays: number;
  video_thruplays: number;
  ctr: string | null;
  cpc: string | null;
  cpm: string | null;
  cost_per_lead: string | null;
  cost_per_conversation: string | null;
  click_to_conversation_rate: string | null;
  landing_page_view_rate: string | null;
  video_thruplay_rate: string | null;
  selected_account_id: string | null;
  comparison: {
    previous_date_from: string;
    previous_date_to: string;
    total_spend: string;
    conversations_started: number;
    leads: number;
    cost_per_conversation: string | null;
    spend_change: string | null;
    conversations_change: string | null;
    leads_change: string | null;
    cost_per_conversation_change: string | null;
  };
  alerts: {
    severity: string;
    code: string;
    account_external_id: string;
    campaign_external_id: string;
    campaign_name: string;
    title: string;
    description: string;
  }[];
  recommendations: {
    rank: number;
    action: "increase" | "keep" | "reduce" | "pause" | "insufficient_data";
    account_external_id: string;
    campaign_external_id: string;
    campaign_name: string;
    score: number;
    result_metric: string;
    results: number;
    cost_per_result: string | null;
    suggested_budget_change_percent: number;
    reason: string;
  }[];
  accounts: {
    account_external_id: string;
    account_name: string;
    currency: string;
    spend: string;
    impressions: number;
    clicks: number;
    conversations_started: number;
    leads: number;
    ctr: string | null;
    cpc: string | null;
    cost_per_conversation: string | null;
  }[];
  campaigns: {
    account_external_id: string;
    account_name: string;
    currency: string;
    campaign_external_id: string;
    campaign_name: string;
    status: string;
    effective_status: string;
    spend: string;
    impressions: number;
    clicks: number;
    unique_clicks: number;
    link_clicks: number;
    outbound_clicks: number;
    landing_page_views: number;
    leads: number;
    purchases: number;
    conversations_started: number;
    messaging_connections: number;
    video_plays: number;
    video_thruplays: number;
    ctr: string | null;
    cpc: string | null;
    cpm: string | null;
    cost_per_lead: string | null;
    cost_per_conversation: string | null;
    click_to_conversation_rate: string | null;
    landing_page_view_rate: string | null;
    video_thruplay_rate: string | null;
    attributed_revenue: string;
    attributed_revenue_currency: string | null;
    attributed_leads: number;
    roas: string | null;
    romi: string | null;
    attribution_confidence: string | null;
  }[];
  data_as_of: string | null;
};

function currency(value: string | number, code = "USD") {
  return new Intl.NumberFormat("ru-RU", {
    style: "currency",
    currency: code,
    maximumFractionDigits: 2,
  }).format(Number(value || 0));
}

function change(value: string | null, inverse = false) {
  if (value === null) return "Нет данных за прошлый период";
  const numeric = Number(value) * 100;
  const sign = numeric > 0 ? "+" : "";
  const direction = inverse
    ? numeric <= 0
      ? "лучше"
      : "хуже"
    : numeric >= 0
      ? "выше"
      : "ниже";
  return `${sign}${numeric.toLocaleString("ru-RU", {
    maximumFractionDigits: 1,
  })}% · ${direction} прошлого периода`;
}

const recommendationLabel = {
  increase: "Увеличить",
  keep: "Оставить",
  reduce: "Снизить",
  pause: "Остановить",
  insufficient_data: "Мало данных",
};

export default function MarketingPage() {
  const search = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const { filters } = useFilters();
  const query = queryString(filters);
  const selectedAccount = search.get("meta_account_id") || "";
  const metaQuery = new URLSearchParams(query);
  if (selectedAccount) metaQuery.set("account_id", selectedAccount);
  const [showStopped, setShowStopped] = useState(false);
  const [selectedCampaignId, setSelectedCampaignId] = useState("");
  const [selectedEmployeeId, setSelectedEmployeeId] = useState("");
  const overview = useQuery({
    queryKey: ["marketing", query],
    queryFn: () => api<Overview>(`/marketing/overview?${query}`),
  });
  const metaStatus = useQuery({
    queryKey: ["meta-status"],
    queryFn: () => api<MetaStatus>("/marketing/meta/status"),
    refetchInterval: 60_000,
  });
  const meta = useQuery({
    queryKey: ["meta-overview", metaQuery.toString()],
    queryFn: () =>
      api<MetaOverview>(`/marketing/meta/overview?${metaQuery.toString()}`),
    refetchInterval: 300_000,
  });
  const funnel = useQuery({
    queryKey: ["meta-funnel", metaQuery.toString()],
    queryFn: () => api<MetaFunnel>(`/marketing/meta/funnel?${metaQuery.toString()}`),
    refetchInterval: 300_000,
  });
  const quality = useQuery({
    queryKey: ["marketing-source-quality", query],
    queryFn: () => api<DataQuality>(`/analytics/quality?${query}`),
    refetchInterval: 300_000,
  });
  const employees = useQuery({
    queryKey: ["marketing-task-employees"],
    queryFn: () => api<{ items: TelegramEmployee[] }>("/telegram/employees"),
  });
  const telegramTasks = useQuery({
    queryKey: ["marketing-tasks"],
    queryFn: () => api<TelegramTasks>("/telegram/tasks"),
    refetchInterval: 30_000,
  });
  const createTask = useMutation({
    mutationFn: (input: { employee_id: string; title: string; description: string; due_at: string }) =>
      api<TelegramTask>("/telegram/tasks", { method: "POST", body: JSON.stringify(input) }),
    onSuccess: () => telegramTasks.refetch(),
  });
  const focusedCampaign = funnel.data?.campaigns.find((item) => item.campaign_external_id === selectedCampaignId)
    || funnel.data?.campaigns[0];
  const taskCards = focusedCampaign ? campaignTasks(focusedCampaign) : [];
  const activeEmployees = employees.data?.items.filter((item) => item.is_active) || [];
  const taskForCard = (title: string) => telegramTasks.data?.items.find((item) => item.title === title);
  const taskState = (task: TelegramTask | undefined) => {
    if (!task) return "предложено";
    if (task.status === "completed" && task.completion_note?.toLowerCase().includes("verified")) return "проверено";
    if (task.status === "completed") return "выполнено";
    return "назначено";
  };
  const funnelStages = focusedCampaign ? [
    { stage: "Обращения CRM", count: focusedCampaign.matched_leads },
    { stage: "Записи", count: focusedCampaign.booked_leads },
    { stage: "Визиты", count: focusedCampaign.visited_leads },
    { stage: "Оплаты", count: focusedCampaign.paid_leads },
  ] : [];

  function chooseMetaAccount(value: string) {
    const params = new URLSearchParams(search.toString());
    value
      ? params.set("meta_account_id", value)
      : params.delete("meta_account_id");
    router.push(`${pathname}?${params.toString()}`);
  }
  const availableMetaAccounts =
    metaStatus.data?.accounts.filter((account) => account.account_status !== 0) ?? [];
  const metaTokenExpired = metaStatus.data?.accounts.some((account) =>
    /token|oauth|error 190|access.*expired|session.*expired/i.test(account.last_error ?? ""),
  );

  return (
    <>
      <PageHeader
        title="Маркетинг"
        subtitle="Какая реклама приносит обращения и куда направить бюджет"
        action={<DateFilters />}
      />

      {metaTokenExpired && (
        <section className="panel">
          <div className="error-box">
            Истёк доступ к Meta Ads. Попросите администратора переподключить Meta.
          </div>
        </section>
      )}

      <DataState loading={meta.isLoading} error={meta.error}>
        {meta.data && (
          <>
            <section className="panel">
              <div className="panel-head">
                <div>
                  <h2>Рекламный кабинет</h2>
                  <p>Фильтр применяется ко всем показателям и кампаниям ниже.</p>
                </div>
                <select
                  aria-label="Рекламный кабинет Meta"
                  value={selectedAccount}
                  onChange={(event) => chooseMetaAccount(event.target.value)}
                >
                  <option value="">Все кабинеты</option>
                  {availableMetaAccounts.map((account) => (
                    <option
                      key={account.external_account_id}
                      value={account.external_account_id}
                    >
                      {account.name}
                    </option>
                  ))}
                </select>
              </div>
            </section>
            <section className="metric-grid">
              <Metric
                label="Расход Meta"
                value={currency(meta.data.total_spend, meta.data.currency || "USD")}
                note={change(meta.data.comparison.spend_change, true)}
              />
              <Metric
                label="WhatsApp-диалоги"
                value={meta.data.conversations_started.toLocaleString("ru-RU")}
                note={`${change(meta.data.comparison.conversations_change)} · Цена: ${
                  meta.data.cost_per_conversation
                    ? currency(
                        meta.data.cost_per_conversation,
                        meta.data.currency || "USD",
                      )
                    : "—"
                  }`}
              />
              <Metric
                label="Цена диалога"
                value={
                  meta.data.cost_per_conversation
                    ? currency(meta.data.cost_per_conversation, meta.data.currency || "USD")
                    : "—"
                }
                note={change(meta.data.comparison.cost_per_conversation_change, true)}
              />
              <Metric
                label="Лиды Meta"
                value={meta.data.leads.toLocaleString("ru-RU")}
                note={change(meta.data.comparison.leads_change)}
              />
            </section>
            <section className="panel marketing-chart">
              <div className="panel-head"><div><h2>Сравнение активных кампаний</h2><p>Расход и количество WhatsApp-диалогов за выбранный период</p></div></div>
              <ResponsiveContainer width="100%" height={320}>
                <BarChart data={meta.data.campaigns.filter(item=>item.effective_status==="ACTIVE"||item.effective_status==="UNKNOWN").slice(0,8)} layout="vertical" margin={{left:20,right:25}}>
                  <CartesianGrid strokeDasharray="3 3" horizontal={false}/><XAxis type="number"/><YAxis type="category" dataKey="campaign_name" width={180} tick={{fontSize:11}}/><Tooltip formatter={(value,name)=>name==="spend"?currency(Number(value),meta.data?.currency||"USD"):Number(value).toLocaleString("ru-RU")}/><Bar dataKey="spend" name="Расход" fill="#2F725B" radius={[0,6,6,0]}/><Bar dataKey="conversations_started" name="Диалоги" fill="#B9D7C8" radius={[0,6,6,0]}/>
                </BarChart>
              </ResponsiveContainer>
            </section>
            <section className="panel budget-advisor">
              <div className="panel-head">
                <div>
                  <p className="eyebrow">Решение, а не набор цифр</p>
                  <h2>Куда перераспределить бюджет</h2>
                  <p>Кампании ранжируются по цене WhatsApp-диалога, а если диалогов нет — по цене лида Meta.</p>
                </div>
              </div>
              <div className="recommendation-list">
                {meta.data.recommendations.map((item) => (
                  <article className={`recommendation-card ${item.action}`} key={`${item.account_external_id}:${item.campaign_external_id}`}>
                    <div className="recommendation-rank">#{item.rank}</div>
                    <div>
                      <strong>{item.campaign_name}</strong>
                      <small>{item.results} · {item.result_metric} · цена {item.cost_per_result ? currency(item.cost_per_result, meta.data.currency || "USD") : "—"}</small>
                      <p>{item.reason}</p>
                    </div>
                    <div className="recommendation-decision">
                      <span className={`decision ${item.action}`}>{recommendationLabel[item.action]}</span>
                      <b>{item.suggested_budget_change_percent > 0 ? "+" : ""}{item.suggested_budget_change_percent}%</b>
                      <small>оценка {item.score}/100</small>
                    </div>
                  </article>
                ))}
                {!meta.data.recommendations.length && <p className="empty">Пока недостаточно результатов для рекомендации.</p>}
              </div>
              <p className="advisor-note">Предложения выше основаны на результатах Meta. Подтверждённые визиты и оплаты из 1С показаны отдельно ниже; изменение бюджета требует решения владельца.</p>
            </section>
            {!!meta.data.alerts.length && (
              <section className="insights">
                <h2>Что требует внимания в Meta Ads</h2>
                {meta.data.alerts.map((alert) => (
                  <article
                    key={`${alert.code}:${alert.account_external_id}:${alert.campaign_external_id}`}
                    className={`insight ${alert.severity}`}
                  >
                    <span>!</span>
                    <div>
                      <strong>
                        {alert.title} · {alert.campaign_name}
                      </strong>
                      <p>{alert.description}</p>
                    </div>
                  </article>
                ))}
              </section>
            )}
            {!selectedAccount && meta.data.accounts.length > 1 && (
              <section className="panel">
                <h2>Сравнение кабинетов</h2>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Кабинет</th>
                        <th>Расход</th>
                        <th>Лиды</th>
                        <th>Диалоги</th>
                        <th>Цена диалога</th>
                      </tr>
                    </thead>
                    <tbody>
                      {meta.data.accounts.map((account) => (
                        <tr key={account.account_external_id}>
                          <td><strong>{account.account_name}</strong></td>
                          <td>{currency(account.spend, account.currency)}</td>
                          <td>{account.leads.toLocaleString("ru-RU")}</td>
                          <td>{account.conversations_started.toLocaleString("ru-RU")}</td>
                          <td>
                            {account.cost_per_conversation
                              ? currency(account.cost_per_conversation, account.currency)
                              : "—"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
            <section className="panel">
              <div className="panel-head"><div><h2>Кампании Meta</h2><p>Остановленные кампании скрыты и не участвуют в рекомендациях</p></div><label className="toggle-row"><input type="checkbox" checked={showStopped} onChange={event=>setShowStopped(event.target.checked)}/><span>Показать остановленные</span></label></div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Кампания</th>
                      <th>Статус</th><th>Кабинет</th>
                      <th>Расход</th>
                      <th>Лиды</th>
                      <th>CPL</th>
                      <th>Диалоги</th>
                      <th>Цена диалога</th>
                      <th>Связанная оплата</th>
                      <th>ROAS / ROMI</th>
                    </tr>
                  </thead>
                  <tbody>
                    {meta.data.campaigns.filter(campaign=>showStopped||campaign.effective_status==="ACTIVE"||campaign.effective_status==="UNKNOWN").map((campaign) => (
                      <tr
                        key={`${campaign.account_external_id}:${campaign.campaign_external_id}`}
                      >
                        <td>
                          <strong>{campaign.campaign_name}</strong>
                        </td>
                        <td>
                          {campaign.attribution_confidence
                            ? currency(
                                campaign.attributed_revenue,
                                campaign.attributed_revenue_currency || "KZT",
                              )
                            : "Нет доказанной связи"}
                          {campaign.attributed_leads > 0 && (
                            <small> · {campaign.attributed_leads} пациентов</small>
                          )}
                        </td>
                        <td>Эффект кампании не доказан</td>
                        <td><span className={`campaign-status ${campaign.effective_status.toLowerCase()}`}>{campaign.effective_status==="ACTIVE"?"Активна":campaign.effective_status==="UNKNOWN"?"Статус не получен":"Остановлена"}</span></td><td>{campaign.account_name}</td>
                        <td>{currency(campaign.spend, campaign.currency)}</td>
                        <td>{campaign.leads.toLocaleString("ru-RU")}</td>
                        <td>
                          {campaign.cost_per_lead
                            ? currency(
                                campaign.cost_per_lead,
                                campaign.currency,
                              )
                            : "—"}
                        </td>
                        <td>
                          {campaign.conversations_started.toLocaleString("ru-RU")}
                        </td>
                        <td>
                          {campaign.cost_per_conversation
                            ? currency(
                                campaign.cost_per_conversation,
                                campaign.currency,
                              )
                            : "—"}
                        </td>
                      </tr>
                    ))}
                    {!meta.data.campaigns.length && (
                      <tr>
                        <td colSpan={10} className="empty">
                          За выбранный период рекламы нет.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </DataState>

      <DataState loading={funnel.isLoading} error={funnel.error}>
        {funnel.data && (
          <section className="panel marketing-workspace">
            <div className="panel-head">
              <div><p className="eyebrow">Рабочее место маркетинга</p><h2>Одна кампания: от расхода до оплаты</h2></div>
              {focusedCampaign && <label>Кампания{" "}
                <select value={focusedCampaign.campaign_external_id} onChange={(event) => setSelectedCampaignId(event.target.value)}>
                  {funnel.data.campaigns.map((item) => <option key={`${item.account_external_id}:${item.campaign_external_id}`} value={item.campaign_external_id}>{item.campaign_name}</option>)}
                </select>
              </label>}
            </div>
            {focusedCampaign ? (
              <>
                <div className="metric-grid four">
                  <Metric label="Расход Meta" value={currency(focusedCampaign.spend, focusedCampaign.spend_currency)} />
                  <Metric label="Лиды Meta / CRM" value={`${focusedCampaign.meta_leads} / ${focusedCampaign.matched_leads}`} />
                  <Metric label="Визиты / оплаты" value={`${focusedCampaign.visited_leads} / ${focusedCampaign.paid_leads}`} />
                  <Metric label="Связанная оплата пациента 1С" value={focusedCampaign.revenue_currency && focusedCampaign.linked_patient_payment !== null ? currency(focusedCampaign.linked_patient_payment, focusedCampaign.revenue_currency) : "—"} />
                </div>
                <div className="marketing-work-grid">
                  <div className="marketing-work-chart">
                    <h3>Воронка подтверждённых событий</h3>
                    <ResponsiveContainer width="100%" height={250}>
                      <BarChart data={funnelStages} layout="vertical" margin={{ left: 12, right: 24 }}>
                        <CartesianGrid strokeDasharray="3 3" horizontal={false} />
                        <XAxis type="number" allowDecimals={false} />
                        <YAxis type="category" dataKey="stage" width={120} tick={{ fontSize: 12 }} />
                        <Tooltip />
                        <Bar dataKey="count" name="Количество" fill="#2F725B" radius={[0, 6, 6, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                    <div className="marketing-work-ratios">
                      <span>CPL {focusedCampaign.cpl ? currency(focusedCampaign.cpl, focusedCampaign.spend_currency) : "—"}</span>
                      <span>CAC {focusedCampaign.cac ? currency(focusedCampaign.cac, focusedCampaign.spend_currency) : "—"}</span>
                      <span>Эффект кампании: не доказан</span>
                    </div>
                  </div>
                  <div className="marketing-work-quality">
                    <h3>Качество данных</h3>
                    <p>{focusedCampaign.data_gap || "Оплата связана с пациентом по правилу сопоставления. Причинный эффект кампании не доказан без прямого ключа или эксперимента."}</p>
                    <small>Meta: {metaStatus.data?.accounts.find((account) => account.external_account_id === focusedCampaign.account_external_id)?.last_synced_at ? new Date(metaStatus.data.accounts.find((account) => account.external_account_id === focusedCampaign.account_external_id)!.last_synced_at!).toLocaleString("ru-RU") : "дата синхронизации неизвестна"}</small>
                    {quality.isLoading && <small>Проверяем источники 1С…</small>}
                    {quality.error && <small>Статус источников 1С недоступен.</small>}
                    {quality.data?.datasets.filter((source) => ["leads", "appointments", "revenue", "attribution"].includes(source.key)).map((source) =>
                      <div className="marketing-source-row" key={source.key}><span>{source.name}</span><strong>{source.record_count} · {source.status}</strong></div>
                    )}
                    <details><summary>Правила расчёта и ID</summary><p>{funnel.data.definition}</p><p>{funnel.data.id_contract}</p><p>Связанная оплата пациента не считается ROMI и не подтверждает эффект рекламы.</p></details>
                  </div>
                </div>
                <div className="marketing-work-tasks">
                  <div><h3>Три следующих решения</h3><p>Сохранение использует очередь Telegram-задач. Состояния: предложено → назначено → выполнено → проверено.</p></div>
                  {!activeEmployees.length && <p className="hint">Нет активных сотрудников Telegram. Карточки остаются предложениями.</p>}
                  <div className="marketing-task-grid">{taskCards.map((task) => {
                    const saved = taskForCard(task.title);
                    return <article className="marketing-task-card" key={task.title}>
                    <div className="marketing-task-head"><span>{task.kind}</span><strong>{taskState(saved)}</strong></div>
                    <h4>{task.title}</h4>
                    <dl><dt>Цель</dt><dd>{task.goal}</dd><dt>Владелец</dt><dd>{task.owner}</dd><dt>Действие</dt><dd>{task.action}</dd><dt>Доказательство результата</dt><dd>{task.evidence}</dd><dt>Блокировка</dt><dd>{task.blocker}</dd></dl>
                    </article>;
                  })}</div>
                  <div className="marketing-task-save">
                    <label>Назначить сотрудника<select value={selectedEmployeeId} onChange={(event) => setSelectedEmployeeId(event.target.value)}><option value="">Выберите сотрудника</option>{activeEmployees.map((employee) => <option key={employee.id} value={employee.id}>{employee.display_name}</option>)}</select></label>
                    {focusedCampaign && <button type="button" disabled={!selectedEmployeeId || createTask.isPending || !!taskForCard(taskCards[0]?.title)} onClick={() => {
                      const card = taskCards[0];
                      if (!card || !selectedEmployeeId) return;
                      createTask.mutate({ employee_id: selectedEmployeeId, title: card.title, description: `${card.action}\n\nКампания: ${focusedCampaign.campaign_external_id}\nОжидаемое доказательство: ${card.evidence}\nБлокировка: ${card.blocker}`, due_at: new Date(Date.now() + 2 * 86400000).toISOString() });
                    }}>{createTask.isPending ? "Сохраняем…" : taskForCard(taskCards[0]?.title) ? "Задача сохранена" : "Сохранить проверку как задачу"}</button>}
                    {createTask.error && <small className="error-text">Не удалось сохранить задачу.</small>}
                  </div>
                </div>
              </>
            ) : <p className="empty">За выбранный период нет кампаний с расходами.</p>}
          </section>
        )}
      </DataState>

      <DataState loading={overview.isLoading} error={overview.error}>
        {overview.data && (
          <>
            <section className="metric-grid three">
              <Metric
                label="Прочие рекламные расходы"
                value={overview.data.currency ? currency(overview.data.total_spend, overview.data.currency) : "—"}
              />
              <Metric
                label="Связанная выручка"
                value={overview.data.currency ? currency(overview.data.total_attributed_revenue, overview.data.currency) : "—"}
              />
              <Metric
                label="ROAS"
                value={
                  overview.data.roas
                    ? `${Number(overview.data.roas).toFixed(2)}×`
                    : "—"
                }
                tone={Number(overview.data.roas || 0) >= 1 ? "good" : "bad"}
              />
            </section>
            <section className="panel">
              <h2>Другие каналы привлечения</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Источник</th>
                      <th>Затраты</th>
                      <th>Выручка</th>
                      <th>ROAS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {overview.data.sources.map((source) => (
                      <tr key={source.source}>
                        <td>
                          <strong>{source.source}</strong>
                        </td>
                        <td>{source.spend_currency ? currency(source.spend, source.spend_currency) : "—"}</td>
                        <td>{source.revenue_currency ? currency(source.attributed_revenue, source.revenue_currency) : "—"}</td>
                        <td>
                          {source.roas
                            ? `${Number(source.roas).toFixed(2)}×`
                            : "—"}
                        </td>
                      </tr>
                    ))}
                    {!overview.data.sources.length && (
                      <tr>
                        <td colSpan={4} className="empty">
                          Нет данных из других каналов за период
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </DataState>
    </>
  );
}
