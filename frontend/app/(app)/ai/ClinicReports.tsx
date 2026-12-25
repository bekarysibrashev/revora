"use client";

import {useEffect, useRef, useState} from "react";
import {useQuery, useMutation, useInfiniteQuery} from "@tanstack/react-query";
import {api, apiBinary} from "@/shared/api-client";
import "./clinic-reports.css";
import {ClinicAgentStatus, connectionLabel, connectionTone, lastHeartbeat} from "./clinic-agent-status";

type Check = {id:string; label:string; group?:string; status:string; explanation?:string; quote?:string};
type Report = {score:number|null; summary?:string; intent?:string; outcome?:string; next_step?:string; checks?:Check[]; manager_findings?:Array<{title:string; fact:string; action:string; quote?:string}>};
type Call = {id:string; title:string; operator:string; created_at:string; seconds:number; transcript?:string; kcell_external_id?:string|null; result:Report & {comparison?:{variants?:Record<string,Report>}}};

export default function ClinicReports(){
  const [selected,setSelected]=useState<Call|null>(null);
  const [variant,setVariant]=useState("A");
  const [secret,setSecret]=useState("");
  const [search,setSearch]=useState("");
  const [outcome,setOutcome]=useState("");
  const [audioUrl,setAudioUrl]=useState<string|null>(null);
  const [audioError,setAudioError]=useState("");
  const [audioLoading,setAudioLoading]=useState(false);
  const audioRequest=useRef<AbortController|null>(null);
  useEffect(()=>()=>{if(audioUrl)URL.revokeObjectURL(audioUrl)},[audioUrl]);
  useEffect(()=>{setAudioUrl(null);setAudioError("");return ()=>{audioRequest.current?.abort()}},[selected?.id]);
  async function loadAudio(call:Call){
    audioRequest.current?.abort();
    const controller=new AbortController();audioRequest.current=controller;
    setAudioLoading(true);setAudioError("");setAudioUrl(null);
    try{const response=await apiBinary(`/iaz/reports/${encodeURIComponent(call.id)}/audio`,{signal:controller.signal});const blob=await response.blob();if(!controller.signal.aborted)setAudioUrl(URL.createObjectURL(blob))}
    catch{if(!controller.signal.aborted)setAudioError("Не удалось получить запись из Kcell. Проверьте подключение телефонии в Revora.")}
    finally{if(audioRequest.current===controller)setAudioLoading(false)}
  }
  const reports=useInfiniteQuery({queryKey:["clinic-reports"],initialPageParam:0,
    queryFn:({pageParam})=>api<{items:Call[];has_more:boolean}>(`/iaz/reports?offset=${pageParam}&limit=100`),
    getNextPageParam:(page,all)=>page.has_more?all.reduce((count,item)=>count+item.items.length,0):undefined,
    refetchInterval:30000});
  const connection=useQuery({queryKey:["clinic-connection"],queryFn:()=>api<ClinicAgentStatus>("/iaz/status"),refetchInterval:30000});
  const openReport=useMutation({mutationFn:(id:string)=>api<Call>(`/iaz/reports/${encodeURIComponent(id)}`),onSuccess:call=>{setSelected(call);setVariant("A")}});
  const token=useMutation({mutationFn:()=>api<{secret:string}>("/iaz/tokens",{method:"POST",body:JSON.stringify({name:"SAN DENTAL сервер"})}),onSuccess:data=>setSecret(data.secret)});
  const report=selected?.result?.comparison ? selected.result.comparison.variants?.[variant] : selected?.result;
  const syncAgent=connection.data?.agents.find(agent=>agent.state==="online")??connection.data?.agents[0];
  const items=reports.data?.pages.flatMap(page=>page.items)||[];
  const resultOf=(call:Call)=>call.result?.comparison?.variants?.A||call.result;
  const filtered=items.filter(call=>{
    const result=resultOf(call);
    return (!outcome||result?.outcome===outcome)&&[call.title,call.operator,result?.intent].some(value=>(value||"").toLowerCase().includes(search.toLowerCase()));
  });
  const statusLabels:Record<string,string>={"да":"Выполнено","частично":"Частично","нет":"Не выполнено","не применимо":"Не требуется","не определено":"Не оценено"};
  return <div className="clinic-reports">
    <header className="clinic-reports-header"><div><h1>{selected?"Разбор звонка":"Звонки"}</h1><p>Аналитика SAN DENTAL</p></div>{selected?<button onClick={()=>setSelected(null)}>← Все звонки</button>:<button onClick={()=>token.mutate()} disabled={token.isPending}>Подключить компьютер клиники</button>}</header>
    {secret&&<section className="clinic-reports-notice"><strong>Токен подключения</strong><p>Скопируйте токен сейчас. Он показывается один раз.</p><input readOnly value={secret} aria-label="Токен подключения"/><button onClick={()=>navigator.clipboard.writeText(secret)}>Копировать</button><button onClick={()=>setSecret("")}>Закрыть</button></section>}
    {token.isError&&<p role="alert">Не удалось создать токен. Доступен владельцу и управляющему.</p>}
    {openReport.isError&&<p role="alert">Не удалось открыть отчёт. Попробуйте ещё раз.</p>}
    {!selected&&<section className="clinic-agent-panel" aria-label="Статус компьютера клиники">
      <div className="clinic-agent-heading"><div><h2>Компьютер клиники</h2><p>Фоновый агент получает звонки и возвращает результаты аналитики в Revora.</p></div><span className={`clinic-agent-status ${connectionTone(connection.data)}`}>{connectionLabel(connection.data, connection.isError)}</span></div>
      <div className="clinic-agent-grid">
        <div><small>Последняя проверка связи</small><strong>{lastHeartbeat(connection.data)}</strong></div>
        <div><small>В очереди</small><strong>{connection.data ? connection.data.queued + connection.data.claimed : "—"}</strong></div>
        <div><small>Обработано сегодня</small><strong>{connection.data?.done_today ?? "—"}</strong></div>
        <div><small>Ошибок сегодня</small><strong>{connection.data?.failed_today ?? "—"}</strong></div>
      </div>
      {connection.data?.oldest_queued_minutes != null && <p className="clinic-agent-note">Самый старый звонок ждёт {connection.data.oldest_queued_minutes} мин.</p>}
      {syncAgent?.last_error && <p className="clinic-agent-error" role="alert">Агент сообщил об ошибке обработки. Нажмите «Проверить связь»; если ошибка повторится, обратитесь к администратору.</p>}
      {(!connection.data || connection.data.overall !== "online") && <p className="clinic-agent-help">Оставьте компьютер клиники включённым и проверьте, что агент запущен. Новые звонки появятся после восстановления связи.</p>}
      <button className="clinic-agent-retry" onClick={()=>connection.refetch()} disabled={connection.isFetching}>{connection.isFetching?"Проверяем…":"Проверить связь"}</button>
    </section>}
    {reports.isError&&<p role="alert">Не удалось получить отчёты. Проверьте подключение и права доступа.</p>}
    {reports.isLoading&&<p>Загружаем звонки…</p>}
    {!selected&&reports.data&&<><div className="clinic-filters">{[["","Все звонки"],["нужен повторный контакт","Нужен повторный контакт"],["вопрос не решён","Вопрос не решён"],["договорённость","Есть договорённость"]].map(([value,label])=><button key={value} className={outcome===value?"active":""} onClick={()=>setOutcome(value)}>{label}<strong>{value?items.filter(call=>resultOf(call)?.outcome===value).length:items.length}</strong></button>)}</div><input className="clinic-search" aria-label="Поиск звонков" placeholder="Найти по теме, названию или сотруднику" value={search} onChange={event=>setSearch(event.target.value)}/><section className="clinic-reports-table"><div className="clinic-reports-table-head"><span>Звонок</span><span>Сотрудник</span><span>Оценка</span></div>{filtered.length===0?<p className="clinic-reports-empty">{items.length?"Подходящих звонков нет.":"Отчёты появятся после подключения компьютера клиники."}</p>:filtered.map(call=><button className="clinic-report-row" key={call.id} onClick={()=>openReport.mutate(call.id)}><span><strong>{resultOf(call)?.intent||call.title}</strong><small>{new Date(call.created_at).toLocaleString("ru-RU")} · {Math.round(call.seconds/60)} мин</small></span><span>{call.operator||"Не указан"}</span><span>{call.result?.comparison?.variants?.B?.score??call.result?.score??"—"}</span></button>)}</section>{reports.hasNextPage&&<div className="clinic-load-more"><p>Фильтры учитывают загруженные звонки: {items.length}.</p><button onClick={()=>reports.fetchNextPage()} disabled={reports.isFetchingNextPage}>{reports.isFetchingNextPage?"Загружаем…":"Показать ещё звонки"}</button></div>}</>}
    {selected&&<><section className="clinic-report-tabs">{["A","B"].map(key=><button key={key} className={variant===key?"active":""} onClick={()=>setVariant(key)}>{key==="A"?"Разбор по сути":"Оценка по чек-листу"}</button>)}</section>{report?<><section className="clinic-report-summary"><small>Результат разговора</small><h2>{report.intent||selected.title}</h2><p>{report.summary}</p><strong>Следующий шаг</strong><p>{report.next_step||"Не определён"}</p></section>{report.manager_findings?.map((finding,i)=><section className="clinic-report-card" key={i}><h3>{finding.title}</h3><p>{finding.fact}</p><p>{finding.action}</p>{finding.quote&&<blockquote>{finding.quote}</blockquote>}</section>)}<section className="clinic-report-card"><h2>Критерии · {report.score==null?"Без оценки":`${report.score} / 100`}</h2><table><thead><tr><th>Критерий</th><th>Оценка</th><th>Пояснение</th></tr></thead><tbody>{report.checks?.map((check,i)=><tr key={check.id||i}><td>{check.label}</td><td>{statusLabels[check.status]||check.status}</td><td>{check.explanation}</td></tr>)}</tbody></table></section></>:<p>Этот отчёт ещё не готов.</p>}<details className="clinic-report-card"><summary>Запись и стенограмма</summary>{selected.kcell_external_id?<><button onClick={()=>loadAudio(selected)} disabled={audioLoading}>{audioLoading?"Загрузка записи…":"Загрузить запись из Kcell"}</button>{audioUrl&&<audio controls src={audioUrl}/>} {audioError&&<p role="alert">{audioError}</p>}</>:<p>Запись находится на компьютере клиники.</p>}<pre>{selected.transcript||"Нет стенограммы"}</pre></details></>}
  </div>;
}
