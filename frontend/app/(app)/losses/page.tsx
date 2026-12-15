"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/shared/api-client";
import { formatOneCWallTime } from "@/modules/losses/one-c-time";

import {
  getLossMap,
  refreshLossMap,
  updateLoss,
  type LossOpportunity,
} from "@/modules/losses";
import {
  DataState,
  DateFilters,
  Metric,
  PageHeader,
  money,
  queryString,
  useFilters,
} from "@/shared/ui";

export default function LossesPage() {
  const { filters } = useFilters();
  const [showAll, setShowAll] = useState(false);
  const query = queryString(filters);
  const client = useQueryClient();
  const employees = useQuery({
    queryKey: ["telegram-employees"],
    queryFn: () => api<{ items: TelegramEmployee[] }>("/telegram/employees"),
  });
  const data = useQuery({
    queryKey: ["loss-map", query],
    queryFn: () => getLossMap(query),
  });
  const refresh = useMutation({
    mutationFn: () => refreshLossMap(query),
    onSuccess: (result) => {
      client.setQueryData(["loss-map", query], result);
    },
  });
  const change = useMutation({
    mutationFn: ({
      id,
      status,
      amount,
      assignedUserId,
    }: {
      id: string;
      status: string;
      amount?: number;
      assignedUserId?: string;
    }) =>
      updateLoss(id, {
        status,
        recovered_amount: amount,
        assigned_user_id: assignedUserId,
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["loss-map", query] }),
  });
  const activeQueue = (data.data?.items || []).filter(
    (item) =>
      ["open", "in_progress"].includes(item.status) &&
      item.priority_level !== "excluded",
  );
  const visibleItems = showAll
    ? activeQueue
    : activeQueue.slice(0, 20);
  const withCallReports = activeQueue.filter(
    (item) => item.call_intelligence?.signals,
  ).length;

  return (
    <>
      <PageHeader
        title="Карта потерь"
        subtitle="Финансовые возможности, которые можно проверить, взять в работу и вернуть"
        action={<DateFilters />}
      />
      <DataState loading={data.isLoading} error={data.error}>
        {data.data && (
          <>
            <section className="metric-grid">
              <Metric
                label="Пациенты под риском"
                value={money(data.data.summary.estimated_total)}
                tone={Number(data.data.summary.estimated_total) > 0 ? "bad" : "good"}
                note="Оценка возможности, не подтверждённая потеря"
              />
              <Metric
                label="Уже возвращено"
                value={money(data.data.summary.recovered_total)}
                tone="good"
                note={`${data.data.summary.recovered_count} закрытых возможностей`}
              />
              <Metric
                label="Уже записались"
                value={String(data.data.summary.booked_count || 0)}
                tone="good"
                note="Повторная запись найдена автоматически"
              />
              <Metric
                label="Требуют контакта"
                value={String(data.data.summary.open_count)}
                note={`${data.data.summary.critical_count} критических`}
              />
              <Metric
                label="В работе"
                value={String(data.data.summary.in_progress_count)}
                note="Назначены действия сотрудникам"
              />
            </section>

            <LossFunnel summary={data.data.summary} />

            <section className="panel loss-agent">
              <div className="loss-agent-robot" aria-hidden="true">
                <i /><i />
                <span />
              </div>
              <div className="loss-agent-copy">
                <small>ИИ-АГЕНТ ВОЗВРАТА · РАБОТАЕТ</small>
                <h2>Собрал очередь из {activeQueue.length} пациентов</h2>
                <p>
                  Показываю первые 20 по приоритету. Отчёты телефонии найдены
                  для {withCallReports} случаев; запись, визит и оплату сверяю с 1С.
                </p>
              </div>
              <div className="loss-agent-result">
                <span>Высокий приоритет</span>
                <strong>
                  {activeQueue.filter((item) => ["critical", "high"].includes(item.priority_level)).length}
                </strong>
                <small>к возврату сейчас</small>
              </div>
            </section>

            <section className="panel loss-toolbar">
              <div>
                <strong>Детерминированный поиск потерь</strong>
                <p>
                  Один кейс — один пациент или номер. Повторные отмены не
                  создают дубли, а последующая запись закрывает кейс автоматически.
                </p>
              </div>
              <button
                className="primary small"
                disabled={refresh.isPending}
                onClick={() => refresh.mutate()}
              >
                {refresh.isPending
                  ? "Пересчитываем…"
                  : data.data.total
                    ? "Пересчитать карту"
                    : "Построить карту"}
              </button>
            </section>

            {refresh.data && (
              <p className="success-box">
                Проверено возможностей: {refresh.data.detected}. Повторный
                расчёт не создаёт дубли.
              </p>
            )}

            <div className="loss-list">
              {visibleItems.map((item) => (
                <LossCard
                  key={item.id}
                  item={item}
                  pending={change.isPending}
                  employees={employees.data?.items.filter((employee) => employee.is_active && employee.linked_user_id) || []}
                  onChange={(status, amount, assignedUserId) =>
                    change.mutate({ id: item.id, status, amount, assignedUserId })
                  }
                />
              ))}
              {!activeQueue.length && (
                <section className="panel quality-empty">
                  <span>₸</span>
                  <div>
                    <strong>Карта ещё не рассчитана</strong>
                    <p>
                      Нажмите «Построить карту». Revora проверит данные
                      выбранного периода и сохранит найденные возможности.
                    </p>
                  </div>
                </section>
              )}
            </div>
            {!!activeQueue.length && (
              <div className="loss-more">
                <button className="quiet" onClick={() => setShowAll((value) => !value)}>
                  {showAll
                    ? "Показать только приоритетную очередь"
                    : `Показать всю активную очередь (${activeQueue.length})`}
                </button>
                {!showAll && data.data.items.length > visibleItems.length && (
                  <span>
                    Остальные случаи скрыты, чтобы команда работала по очереди, а не по бесконечному списку.
                  </span>
                )}
              </div>
            )}
          </>
        )}
      </DataState>
    </>
  );
}

function LossFunnel({ summary }: { summary: {stage_counts:Record<string,number>;stage_amounts:Record<string,string>} }) {
  const stages = ["response", "booking", "visit", "payment"];
  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2>Где обрывается путь пациента</h2>
          <p>Все активные случаи, для которых истёк контрольный срок и не найдено следующее действие.</p>
        </div>
      </div>
      <div className="status-list">
        {stages.map((stage) => {
          const count = summary.stage_counts[stage] || 0;
          const amount = Number(summary.stage_amounts[stage] || 0);
          return (
            <span key={stage}>
              {stageLabel(stage)}
              <strong>{count} · {money(amount)}</strong>
            </span>
          );
        })}
      </div>
    </section>
  );
}

function LossCard({
  item,
  pending,
  employees,
  onChange,
}: {
  item: LossOpportunity;
  pending: boolean;
  employees: TelegramEmployee[];
  onChange: (status: string, amount?: number, assignedUserId?: string) => void;
}) {
  const [amount, setAmount] = useState(item.recovered_amount || "");
  const [assignedUserId, setAssignedUserId] = useState(item.assigned_user_id || "");
  const confidence = Math.round(Number(item.confidence) * 100);
  const evidence = item.evidence || {};
  const signals = item.call_intelligence?.signals;
  return (
    <article className={`loss-card ${item.severity}`}>
      <div className="loss-card-main">
        <div className="loss-card-head">
          <span className={`health-badge ${item.severity}`}>
            Приоритет {item.priority_score}/100
          </span>
          <span className={`loss-status ${item.status}`}>
            {statusLabel(item.status)}
          </span>
        </div>
        <h2>{item.title}</h2>
        <p>
          {item.entity_type === "appointment"
            ? "Потенциально потерянный пациент, а не подтверждённая потеря. В загруженных данных 1С не найдена действующая запись на более позднее время приёма. Время самой отмены и записи за пределами выгрузки могут быть неизвестны."
            : item.description}
        </p>
        <div className="loss-proof">
          <span>
            <small>Дата события</small>
            <strong>{formatOneCWallTime(evidence.starts_at)}</strong>
          </span>
          <span>
            <small>Филиал</small>
            <strong>{stringEvidence(evidence.branch_name, "Не указан")}</strong>
          </span>
          <span>
            <small>Врач</small>
            <strong>{stringEvidence(evidence.doctor_name, "Не указан")}</strong>
          </span>
          <span>
            <small>Направление</small>
            <strong>{stringEvidence(evidence.direction_name, "Не указано")}</strong>
          </span>
          <span>
            <small>Причина отмены</small>
            <strong>{evidence.cancellation_reason_available ? "Передана из 1С" : "Не передана из 1С"}</strong>
          </span>
          <span>
            <small>История пациента</small>
            <strong>{visitHistory(evidence)}</strong>
          </span>
          {typeof evidence.source === "string" && (
            <span>
              <small>Источник</small>
              <strong>{sourceLabel(evidence.source)}</strong>
            </span>
          )}
          {item.entity_type === "appointment" && <span>
            <small>Номер телефона</small>
            <strong>{item.contact_phone || "Недоступен — проверьте карточку пациента в 1С"}</strong>
          </span>}
          {item.entity_type !== "appointment" && item.contact_phone && <span><small>Номер телефона</small><strong>{item.contact_phone}</strong></span>}
          {item.entity_type === "appointment" && !item.contact_phone && typeof evidence.patient_external_id === "string" && (
            <span>
              <small>Идентификатор пациента в 1С</small>
              <strong>{evidence.patient_external_id}</strong>
            </span>
          )}
        </div>
        {!!item.priority_reasons.length && (
          <div className="loss-priority-reasons">
            {item.priority_reasons.map((reason) => <span key={reason}>{reason}</span>)}
          </div>
        )}
        {item.call_intelligence && (
          <div className="loss-call-report">
            <div>
              <small>Телефония</small>
              <strong>
                {item.call_intelligence.attempts} попыток · {item.call_intelligence.connected ? "разговор состоялся" : "нет разговора"}
              </strong>
            </div>
            <div>
              <small>Результат ИИ-аналитика</small>
              <strong>{callResultLabel(signals)}</strong>
            </div>
          </div>
        )}
        <div className="loss-action">
          <small>Следующее действие</small>
          <strong>{item.recommended_action}</strong>
        </div>
      </div>
      <div className="loss-card-money">
        <small>{amountLevelLabel(item.amount_level)}</small>
        {item.amount_level === "unknown" ? (
          <strong>Приоритет {item.priority_score}/100</strong>
        ) : item.amount_level === "forecast" && item.amount_range_low && item.amount_range_high ? (
          <strong className="loss-money-range">
            {money(item.amount_range_low)}–{money(item.amount_range_high)}
          </strong>
        ) : (
          <strong>{money(item.estimated_amount)}</strong>
        )}
        <span>
          {item.amount_level === "confirmed" ? "По истории оплаты пациента" : item.amount_level === "forecast" ? `Прогноз · уверенность ${confidence}%` : "Сумма пока неизвестна"}
        </span>
        {item.status === "recovered" ? (
          <b className="good">Возвращено {money(item.recovered_amount)}</b>
        ) : item.status === "booked" ? (
          <b className="good">Пациент уже записался повторно</b>
        ) : (
          <div className="loss-controls">
            {item.status === "open" && (
              <>
                <select value={assignedUserId} onChange={(event) => setAssignedUserId(event.target.value)}>
                  <option value="">Выберите сотрудника</option>
                  {employees.map((employee) => (
                    <option key={employee.id} value={employee.linked_user_id || ""}>{employee.full_name}</option>
                  ))}
                </select>
                <button
                  disabled={pending || !assignedUserId}
                  onClick={() => onChange("in_progress", undefined, assignedUserId)}
                >
                  Назначить и отправить в Telegram
                </button>
              </>
            )}
            {item.status === "in_progress" && (
              <>
                <input
                  type="number"
                  min="0"
                  placeholder="Возвращено, ₸"
                  value={amount}
                  onChange={(event) => setAmount(event.target.value)}
                />
                <button
                  className="primary"
                  disabled={pending || Number(amount) <= 0}
                  onClick={() => onChange("recovered", Number(amount))}
                >
                  Зафиксировать результат
                </button>
              </>
            )}
            {item.status !== "dismissed" && (
              <button
                className="quiet"
                disabled={pending}
                onClick={() => onChange("dismissed")}
              >
                Не является потерей
              </button>
            )}
          </div>
        )}
      </div>
    </article>
  );
}

type TelegramEmployee = {
  id: string;
  linked_user_id: string | null;
  full_name: string;
  is_active: boolean;
};

function statusLabel(status: LossOpportunity["status"]) {
  return {
    open: "Требует контакта",
    in_progress: "В работе",
    booked: "Записался",
    recovered: "Возвращено",
    dismissed: "Не является потерей",
  }[status];
}

function stageLabel(value: unknown) {
  return {
    response: "Ответ на обращение",
    booking: "Обращение → запись",
    visit: "Запись → визит",
    payment: "Лечение → оплата",
  }[String(value)] || "Требует проверки";
}

function reasonLabel(value: unknown) {
  return {
    missed_without_callback: "Не найден обратный звонок за 30 минут",
    whatsapp_unanswered_after_sla: "Нет ответа в WhatsApp более 30 минут",
    no_patient_or_appointment_after_14_days: "За 14 дней не появились пациент и запись",
    cancelled: "Отмена без последующей активной записи",
    no_show: "Неявка без последующей активной записи",
  }[String(value)] || "Есть подтверждённый обрыв воронки";
}

function stringEvidence(value: unknown, fallback: string) {
  return typeof value === "string" && value.trim() ? value : fallback;
}

function formatDate(value: unknown) {
  if (typeof value !== "string") return "Не передана из 1С";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? "Не передана из 1С" : parsed.toLocaleString("ru-RU");
}

function visitHistory(evidence: Record<string, unknown>) {
  const visits = Number(evidence.patient_visit_count || 0);
  const lastVisit = formatDate(evidence.patient_last_visit_at);
  return visits > 0 ? `${visits} визитов; последний — ${lastVisit}` : "История визитов не передана";
}

function sourceLabel(value: string) {
  return { kcell: "Kcell", whatsapp: "WhatsApp", meta: "Meta Ads" }[value] || value;
}

function amountLevelLabel(level: LossOpportunity["amount_level"]) {
  return {
    confirmed: "Подтверждённая сумма",
    forecast: "Прогнозный диапазон",
    unknown: "Сумма неизвестна",
  }[level];
}

function callResultLabel(signals: Record<string, unknown> | null | undefined) {
  if (!signals) return "Нет структурированного отчёта";
  if (signals.do_not_contact === true) return "Не связываться";
  if (signals.eligible === false) return "Нужна ручная проверка";
  return {
    accepted: "Согласовал запись — проверить в 1С",
    offered: "Запись предложена",
    declined: "Отказался от записи",
    not_offered: "Запись не предложена",
    unknown: "Нужна ручная проверка",
  }[String(signals.appointment_status)] || "Отчёт получен";
}
