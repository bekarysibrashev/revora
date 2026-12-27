"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/shared/api-client";
import ContactsPage from "../contacts/page";
import { AsOf, DataState, DateFilters, Metric, PageHeader, money, percent, queryString, useFilters } from "@/shared/ui";

type Sales = { leads_total: number; leads_new: number; leads_won: number; leads_lost: number; lead_conversion_rate: string; appointments_total: number; appointments_completed: number; appointments_cancelled: number; appointments_no_show: number; appointment_completion_rate: string; paid_revenue: string; meta: { data_as_of: string | null } };
type Task = { id: string; opportunity_id: string; title: string; loss_type: string; priority: string; source_at: string | null; assigned_user_id: string | null; due_at: string; next_action: string; status: string; contact_channel: string | null; contact_result: string | null; patient_reply: string | null; phone_masked: string | null; phone_e164: string | null; whatsapp_conversation_id: string | null };
type Tasks = { items: Task[]; overdue: number; due_today: number };
type Assignee = { id: string; name: string };

export default function SalesPage() {
  const [tab, setTab] = useState<"overview" | "tasks" | "inquiries">("overview");
  const [taskFilter, setTaskFilter] = useState<"today" | "overdue" | "all">("today");
  const { filters } = useFilters();
  const q = queryString(filters);
  const client = useQueryClient();
  const overview = useQuery({ queryKey: ["sales", q], queryFn: () => api<Sales & { patients_total: number; patients_primary: number; patients_repeat: number; arrivals_by_source?: { source: string; patients: number }[] }>(`/sales/overview?${q}`), enabled: tab === "overview", refetchInterval: 60000 });
  const inquiries = useQuery({ queryKey: ["sales-inquiries", q], queryFn: () => api<{ summary: { total: number; from_kcell: number; from_whatsapp: number } }>(`/contacts/new?${q}&page_size=1`), enabled: tab === "overview", refetchInterval: 60000 });
  const tasks = useQuery({ queryKey: ["sales-tasks"], queryFn: () => api<Tasks>("/sales/tasks"), enabled: tab === "tasks", refetchInterval: 60000 });
  const assignees = useQuery({ queryKey: ["sales-task-assignees"], queryFn: () => api<Assignee[]>("/sales/task-assignees"), enabled: tab === "tasks" });
  const change = useMutation({
    mutationFn: ({ id, due_at, next_action, assigned_user_id }: { id: string; due_at: string; next_action: string; assigned_user_id?: string }) => api<Task>(`/sales/tasks/${id}`, { method: "PATCH", body: JSON.stringify({ due_at, next_action, assigned_user_id }) }),
    onSuccess: (saved) => {
      client.setQueryData<Tasks>(["sales-tasks"], current => current ? {
        ...current,
        items: current.items.map(item => item.id === saved.id ? { ...item, ...saved } : item),
      } : current);
      return client.invalidateQueries({ queryKey: ["sales-tasks"] });
    },
  });
  return <>
    <PageHeader title="Продажи и записи" subtitle="Обращения, источники и подтверждённые посещения" action={tab === "overview" ? <DateFilters /> : undefined} />
    <div className="panel" style={{ display: "flex", gap: 8, marginBottom: 16 }}>
      <button type="button" onClick={() => setTab("tasks")} aria-pressed={tab === "tasks"}>Задачи</button>
      <button type="button" onClick={() => setTab("overview")} aria-pressed={tab === "overview"}>Показатели продаж</button>
      <button type="button" onClick={() => setTab("inquiries")} aria-pressed={tab === "inquiries"}>Новые обращения</button>
    </div>
    {tab === "inquiries" ? <ContactsPage /> : tab === "tasks" ? <DataState loading={tasks.isLoading} error={tasks.error}>
      {tasks.data && <>
        <section className="metric-grid">
          <Metric label="Просрочено" value={String(tasks.data.overdue)} />
          <Metric label="На сегодня" value={String(tasks.data.due_today)} />
          <Metric label="Всего заданий" value={String(tasks.data.items.length)} />
          <Metric label="Контакт зафиксирован" value={String(tasks.data.items.filter(item => item.contact_channel).length)} />
          <Metric label="Повторная запись" value={String(tasks.data.items.filter(item => item.status === "booked").length)} />
          <Metric label="Подтверждена оплата" value={String(tasks.data.items.filter(item => item.status === "recovered").length)} />
          <Metric label="Контакт → запись" value={percent(tasks.data.items.filter(item => item.contact_channel && item.status === "booked").length / Math.max(1, tasks.data.items.filter(item => item.contact_channel).length))} />
        </section>
        <section className="panel"><h2>Задачи отдела продаж</h2>
          <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
            <button type="button" aria-pressed={taskFilter === "today"} onClick={() => setTaskFilter("today")}>Сегодня</button>
            <button type="button" aria-pressed={taskFilter === "overdue"} onClick={() => setTaskFilter("overdue")}>Просрочено</button>
            <button type="button" aria-pressed={taskFilter === "all"} onClick={() => setTaskFilter("all")}>Все</button>
          </div>
          {tasks.data.items.length === 0 ? <p>Пока нет случаев для работы. Создайте Карту потерь после загрузки данных 1С.</p> :
            <div style={{ overflowX: "auto" }}><table style={{ width: "100%", borderSpacing: "0 12px", textAlign: "left" }}>
              <thead><tr><th>Случай</th><th>Контакт</th><th>Ответственный</th><th>Срок</th><th>Следующий шаг</th><th>Статус</th></tr></thead>
              <tbody>{tasks.data.items.filter(task => visibleTask(task, taskFilter)).map(task => <TaskRow key={task.id} task={task} assignees={assignees.data || []} save={change.mutate} pending={change.isPending} />)}</tbody>
            </table></div>}
          {change.error && <p role="alert">{String(change.error)}</p>}
        </section>
      </>}
    </DataState> : <DataState loading={overview.isLoading} error={overview.error}>
      {overview.data && <>
      <section className="metric-grid">
        <Metric label="Пришли пациентов" value={String(overview.data.patients_total)} note="Уникальные пациенты с подтверждённым визитом за период" />
        <Metric label="Первичные пациенты" value={String(overview.data.patients_primary)} />
        <Metric label="Повторные пациенты" value={String(overview.data.patients_repeat)} />
      </section>
      <DataState loading={inquiries.isLoading} error={inquiries.error}>
        {inquiries.data && <section className="metric-grid">
          <Metric label="Новые обращения" value={String(inquiries.data.summary.total)} note="Впервые обратившиеся номера, которых нет среди пациентов 1С" />
          <Metric label="Из Kcell" value={String(inquiries.data.summary.from_kcell)} note="По первому входящему звонку" />
          <Metric label="Из WhatsApp" value={String(inquiries.data.summary.from_whatsapp)} note="По первому входящему сообщению" />
        </section>}
      </DataState>
      <section className="panel"><h2>Откуда пришли пациенты</h2>
        <p>Источник из 1С, а при его отсутствии — первое связанное обращение до визита. Канал связи и рекламный источник могут различаться.</p>
        {overview.data.arrivals_by_source === undefined ? <p>Данные по источникам пока недоступны.</p> : overview.data.arrivals_by_source.length === 0 ? <p>За период нет подтверждённых визитов с карточкой пациента.</p> : <table style={{ width: "100%", textAlign: "left" }}><thead><tr><th>Источник</th><th>Пришли пациентов</th></tr></thead><tbody>{overview.data.arrivals_by_source.map(row => <tr key={row.source}><td>{({kcell: "Kcell", whatsapp: "WhatsApp", unknown: "Источник не установлен"} as Record<string, string>)[row.source] || row.source}</td><td>{row.patients}</td></tr>)}</tbody></table>}
      </section>
      <section className="metric-grid">
        <Metric label="Все лиды" value={String(overview.data.leads_total)} note={`${overview.data.leads_new} новых`} />
        <Metric label="Конверсия" value={percent(overview.data.lead_conversion_rate)} note={`${overview.data.leads_won} выиграно`} />
        <Metric label="Выполнение записей" value={percent(overview.data.appointment_completion_rate)} note={`${overview.data.appointments_completed} завершено`} />
        <Metric label="Оплаченная выручка" value={money(overview.data.paid_revenue)} />
      </section><div className="two-col"><section className="panel"><h2>Воронка лидов</h2>
        <Funnel label="Всего" value={overview.data.leads_total} max={overview.data.leads_total} />
        <Funnel label="Выиграно" value={overview.data.leads_won} max={overview.data.leads_total} />
        <Funnel label="Потеряно" value={overview.data.leads_lost} max={overview.data.leads_total} />
      </section><section className="panel"><h2>Статусы записей</h2><div className="status-list">
        <span>Всего<strong>{overview.data.appointments_total}</strong></span>
        <span>Завершено<strong className="good">{overview.data.appointments_completed}</strong></span>
        <span>Отменено<strong>{overview.data.appointments_cancelled}</strong></span>
        <span>Не пришли<strong className="bad">{overview.data.appointments_no_show}</strong></span>
      </div></section></div><AsOf value={overview.data.meta.data_as_of} /></>}
    </DataState>}
  </>;
}

function TaskRow({ task, assignees, save, pending }: { task: Task; assignees: Assignee[]; save: (value: { id: string; due_at: string; next_action: string; assigned_user_id?: string }) => void; pending: boolean }) {
  const [due, setDue] = useState(localDateTime(task.due_at));
  const [action, setAction] = useState(task.next_action);
  const [assignee, setAssignee] = useState(task.assigned_user_id || "");
  const closed = ["booked", "recovered", "dismissed"].includes(task.status);
  return <tr>
    <td><strong>{task.title}</strong><br /><small>№ {task.opportunity_id.slice(0, 8)} · {task.loss_type} · {task.priority}</small>
      {task.source_at && <><br /><small>{new Date(task.source_at).toLocaleString("ru-RU")}</small></>}</td>
    <td>{task.phone_e164 ? <a href={`tel:${task.phone_e164}`}>{task.phone_e164}</a> : (task.phone_masked || "Номер недоступен")}<br /><small>{task.contact_channel ? `${task.contact_channel}: ${task.contact_result || "—"}` : "Контакта пока нет"}</small>
      {task.patient_reply && <><br /><small>Ответ: {task.patient_reply}</small></>}
      {task.whatsapp_conversation_id && <><br /><a href="/whatsapp">Открыть WhatsApp</a></>}</td>
    <td><select aria-label="Ответственный" value={assignee} onChange={event => setAssignee(event.target.value)} disabled={closed}>
      <option value="">Отдел продаж</option>{assignees.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></td>
    <td><input aria-label="Срок задачи" type="datetime-local" value={due} onChange={event => setDue(event.target.value)} disabled={closed} /></td>
    <td><input aria-label="Следующий шаг" value={action} onChange={event => setAction(event.target.value)} disabled={closed} />
      {!closed && <button type="button" disabled={pending || !due || !action.trim()} onClick={() => save({ id: task.id, due_at: new Date(due).toISOString(), next_action: action, assigned_user_id: assignee || undefined })}>Сохранить</button>}</td>
    <td>{({ pending: "Ожидает", contacted: "Контакт", booked: "Записан", recovered: "Оплата", dismissed: "Закрыт" } as Record<string, string>)[task.status] || task.status}</td>
  </tr>;
}

function visibleTask(task: Task, filter: "today" | "overdue" | "all") {
  if (filter === "all") return true;
  if (["booked", "recovered", "dismissed"].includes(task.status)) return false;
  const due = new Date(task.due_at);
  const now = new Date();
  return filter === "overdue" ? due < now : due.toDateString() === now.toDateString();
}

function localDateTime(value: string) {
  const date = new Date(value);
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 16);
}

function Funnel({ label, value, max }: { label: string; value: number; max: number }) {
  return <div className="funnel"><div><span>{label}</span><strong>{value}</strong></div><i><b style={{ width: `${max ? Math.max(3, value / max * 100) : 0}%` }} /></i></div>;
}
