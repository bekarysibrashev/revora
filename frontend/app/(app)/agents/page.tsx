"use client";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/shared/api-client";
import { PageHeader, useFilters } from "@/shared/ui";
import "./department.css";

type Finding={title:string;observation:string;source_ids:string[];confidence:string;proposed_action:string;success_check:string};
type Run={id:string;agent:string;status:string;created_at:string;date_from:string;date_to:string;error_code:string|null;report:{summary?:string;limitations?:string[];findings?:Finding[]};sources:{id:string;data_as_of:string|null;note:string;payload:unknown}[];task_ids:Record<string,string>};
type Overview={agents:{key:string;title:string;objective:string}[];scheduled_agents:string[];runs:Run[];worker_configured:boolean;provider_configured:boolean;conversation_text_enabled:boolean;schedule:{enabled:boolean;next_run_at:string|null};budget:{limit_kzt:number;reserved_kzt:number;note:string;reservation_per_run_kzt:number}};
const labels:Record<string,string>={queued:"В очереди",running:"Анализирует",completed:"Отчёт готов",failed:"Ошибка",blocked:"Нужна настройка"};
const errors:Record<string,string>={AI_NOT_CONFIGURED:"Не настроен ключ OpenAI",AGENT_OWNER_UNAVAILABLE:"Проверьте доступ владельца",AGENT_BUDGET_LIMIT:"Достигнут лимит отдела",AGENT_INTERRUPTED:"Сервер прервал запуск. Автоповтор отключён, чтобы не списать деньги дважды.",AGENT_INPUT_LIMIT:"Слишком большой объём источников",AGENT_NO_SOURCES:"Нет доступных источников",AGENT_ANALYSIS_FAILED:"Не удалось получить корректный отчёт. Запуск не считается успешным."};
export default function DepartmentPage(){
  const {filters}=useFilters(),client=useQueryClient();
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[selected,setSelected]=useState<string|null>(null),[employee,setEmployee]=useState("");
  const q=useQuery({queryKey:["department"],queryFn:()=>api<Overview>("/agents"),refetchInterval:15000});
  const staff=useQuery({queryKey:["department-staff"],queryFn:()=>api<{items:{id:string;full_name:string;is_active:boolean}[]}>("/telegram/employees")});
  const tasks=useQuery({queryKey:["department-tasks"],queryFn:()=>api<{items:{id:string;title:string;status:string;completion_note:string|null}[]}>("/agents/tasks"),refetchInterval:30000});
  async function perform(fn:()=>Promise<unknown>){setBusy(true);setError("");try{await fn();await client.invalidateQueries({queryKey:["department"]});await client.invalidateQueries({queryKey:["department-tasks"]})}catch(e){setError(e instanceof Error?e.message:"Ошибка действия")}finally{setBusy(false)}}
  function run(agent:string){void perform(()=>api<Run>("/agents/runs",{method:"POST",body:JSON.stringify({agent,date_from:filters.date_from,date_to:filters.date_to,request_id:crypto.randomUUID()})}))}
  const data=q.data,active=data?.runs.find(r=>r.id===selected)||data?.runs[0];
  const ready=!!data?.worker_configured&&!!data?.provider_configured;
  return <div className="department">
    <PageHeader title="ИИ-отдел" subtitle="Проверяет данные, предлагает действия и помогает контролировать выполнение"/>
    <div className="dept-notice">Вся клиника · Период ручного запуска: {filters.date_from} — {filters.date_to}. Фильтр филиала здесь не применяется. Выводы ИИ требуют проверки; действия не выполняются без подтверждения.</div>
    {(error||q.error)&&<div role="alert" className="error-box">{error||(q.error instanceof Error?q.error.message:"Не удалось загрузить отдел")}</div>}
    {q.isLoading&&<p role="status">Загружаю состояние отдела…</p>}
    {data&&<>
      <section className="dept-summary">
        <div><small>Рабочий процесс</small><strong>{ready?"Готов к запуску":"Требуется настройка"}</strong><span>{!data.worker_configured?"Фоновый процесс не включён":!data.provider_configured?"Нет ключа модели":"Очередь сохраняется в базе"}</span></div>
        <div><small>Бюджет отдела на месяц</small><strong>{data.budget.reserved_kzt.toLocaleString("ru-RU")} / {data.budget.limit_kzt.toLocaleString("ru-RU")} ₸</strong><span>Резерв: {data.budget.reservation_per_run_kzt} ₸ на запуск, не фактическая цена</span></div>
        <div><small>Автоматическая проверка</small><strong>{data.schedule.enabled?"Каждые 24 часа":"Выключена"}</strong><button disabled={busy||(!ready&&!data.schedule.enabled)} onClick={()=>{if(window.confirm(data.schedule.enabled?"Отключить ежедневные запуски?":`Включить ежедневный анализ: ${data.scheduled_agents.map(key=>data.agents.find(a=>a.key===key)?.title||key).join(", ")}? Будет использоваться API и лимит отдела.`))void perform(()=>api("/agents/schedule",{method:"PUT",body:JSON.stringify({enabled:!data.schedule.enabled,interval_hours:24})}))}}>{data.schedule.enabled?"Выключить":"Включить"}</button></div>
      </section>
      <p className="dept-muted">{data.budget.note} Тексты разговоров: {data.conversation_text_enabled?"разрешены для анализа":"отключены; доступны только показатели"}. Расписание анализирует последние семь завершённых дней. WhatsApp пока запускается только вручную.</p>
      <section className="dept-grid" aria-label="Сотрудники ИИ-отдела">{data.agents.map(a=>{const latest=data.runs.find(r=>r.agent===a.key);return <article className="dept-agent" key={a.key}><small>{latest?labels[latest.status]||latest.status:"Ещё не запускался"}</small><h2>{a.title}</h2><p>{a.objective}</p><button className="primary" disabled={busy||!ready||latest?.status==="queued"||latest?.status==="running"} onClick={()=>run(a.key)}>Запустить проверку</button></article>})}</section>
      <section className="dept-reports">
        <aside><h2>История проверок</h2>{data.runs.length===0&&<p>Отчётов пока нет. Начните с контроля данных.</p>}{data.runs.map(r=><button key={r.id} className={active?.id===r.id?"selected":""} onClick={()=>setSelected(r.id)}><strong>{data.agents.find(a=>a.key===r.agent)?.title}</strong><span>{labels[r.status]||r.status} · {new Date(r.created_at).toLocaleString("ru-RU")}</span></button>)}</aside>
        <article className="dept-detail">{active?<><h2>{data.agents.find(a=>a.key===active.agent)?.title}</h2><p>{active.date_from} — {active.date_to} · {labels[active.status]}</p>{active.error_code&&<div role="alert" className="error-box">{errors[active.error_code]||"Ошибка запуска: "+active.error_code}</div>}
          {active.report.summary&&<p className="dept-lead">{active.report.summary}</p>}
          {!!active.report.limitations?.length&&<div className="dept-notice"><strong>Ограничения анализа</strong><ul>{active.report.limitations.map((x,i)=><li key={i}>{x}</li>)}</ul></div>}
          {!!active.report.findings?.length&&<label>Исполнитель в Telegram<select value={employee} onChange={e=>setEmployee(e.target.value)}><option value="">Выберите сотрудника</option>{staff.data?.items.filter(x=>x.is_active).map(x=><option key={x.id} value={x.id}>{x.full_name}</option>)}</select></label>}
          {staff.error&&<p>Список сотрудников недоступен. Отправка заданий отключена.</p>}
          {active.report.findings?.map((item,i)=><section className="dept-finding" key={i}><small>Предложение ИИ · Уверенность: {({low:"низкая",medium:"средняя",high:"высокая"} as Record<string,string>)[item.confidence]}</small><h3>{item.title}</h3><p>{item.observation}</p><p><strong>Что сделать: </strong>{item.proposed_action}</p><p><strong>Как проверить результат: </strong>{item.success_check}</p><small>Источники: {item.source_ids.join(", ")}</small><div><button disabled={busy||!employee||!!active.task_ids[String(i)]} onClick={()=>{if(window.confirm("Создать задание выбранному сотруднику и поставить его в очередь Telegram?"))void perform(()=>api(`/agents/runs/${active.id}/tasks`,{method:"POST",body:JSON.stringify({finding_index:i,employee_id:employee})}))}}>{active.task_ids[String(i)]?"Задание создано":"Подтвердить и поручить в Telegram"}</button></div></section>)}
          <h3>На чём основан отчёт</h3>{active.sources.map(s=><details key={s.id}><summary>{s.id} · Данные на: {s.data_as_of?new Date(s.data_as_of).toLocaleString("ru-RU"):"не указано"}</summary><p>{s.note}</p><pre>{JSON.stringify(s.payload,null,2)}</pre></details>)}
        </>:<p>Здесь появятся выводы, ограничения и источники первого отчёта.</p>}</article>
      </section>
      <section className="dept-agent"><h2>Выполнение поручений</h2><p>Отметка сотрудника о выполнении не означает автоматически рост продаж.</p>{tasks.error&&<p>Не удалось загрузить поручения.</p>}{tasks.data?.items.length===0&&<p>Подтверждённых поручений пока нет.</p>}{tasks.data?.items.map(t=><div className="dept-finding" key={t.id}><strong>{t.title}</strong><p>{({pending:"Ожидает доставки",delivered:"Доставлено",accepted:"Принято",completed:"Выполнено",cancelled:"Отменено"} as Record<string,string>)[t.status]||t.status}</p>{t.completion_note&&<p>{t.completion_note}</p>}</div>)}</section>
    </>}
  </div>;
}
