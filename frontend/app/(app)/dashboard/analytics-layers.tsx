"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, ComposedChart, Legend, Line, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "@/shared/api-client";
import { money } from "@/shared/ui";

type Analytics = {
  daily:{day:string;revenue_accrual:string;revenue_payment:string;expenses:string}[];
  weekdays:{weekday:string;appointments:number;completed:number;cancelled:number;no_show:number}[];
  forecast:{available:boolean;reason:string|null;training_days:number;r_squared:string|null;points:{day:string;forecast:string;lower:string;upper:string}[]};
  available_metrics:string[];
  source_note:string;
};
type Overview = {finance:{revenue_accrual:string};sales:{appointments_total:number;appointments_completed:number;appointments_cancelled:number;appointments_no_show:number;appointments_transferred:number}};

const shortDay=(day:string)=>new Date(`${day}T00:00:00`).toLocaleDateString("ru-RU",{day:"2-digit",month:"short"});

export default function AnalyticsLayers({query}:{query:string}) {
  const [noShowRecovery,setNoShowRecovery]=useState(30);
  const [cancelRecovery,setCancelRecovery]=useState(15);
  const analytics=useQuery({queryKey:["dashboard-analytics-layers",query],queryFn:()=>api<Analytics>(`/dashboard/analytics-layers?${query}`)});
  const overview=useQuery({queryKey:["dashboard-analytics-overview",query],queryFn:()=>api<Overview>(`/dashboard/ceo?${query}`)});
  if(analytics.isLoading||overview.isLoading)return <section className="panel analytics-loading">Собираем детальную аналитику из 1С…</section>;
  if(analytics.isError||overview.isError||!analytics.data||!overview.data)return <section className="panel analytics-error">Детальная аналитика временно недоступна.</section>;

  const data=analytics.data; const dashboard=overview.data;
  const daily=data.daily.map(item=>({...item,label:shortDay(item.day),revenue:Number(item.revenue_accrual),payment:Number(item.revenue_payment),expenses:Number(item.expenses)}));
  const sorted=daily.map(item=>item.revenue).sort((a,b)=>a-b);
  const average=daily.length?daily.reduce((sum,item)=>sum+item.revenue,0)/daily.length:0;
  const median=sorted.length?(sorted[Math.floor((sorted.length-1)/2)]+sorted[Math.ceil((sorted.length-1)/2)])/2:0;
  const spread=sorted.length?sorted[sorted.length-1]-sorted[0]:0;
  const sales=dashboard.sales;
  const accounted=sales.appointments_completed+sales.appointments_cancelled+sales.appointments_no_show+sales.appointments_transferred;
  const statusData=[
    {name:"Проведены",value:sales.appointments_completed,color:"#2F725B"},{name:"Отмены",value:sales.appointments_cancelled,color:"#E39B47"},
    {name:"Неявки",value:sales.appointments_no_show,color:"#C85C5C"},{name:"Переносы",value:sales.appointments_transferred,color:"#7585A5"},
    {name:"Другой статус",value:Math.max(0,sales.appointments_total-accounted),color:"#D5DAD6"},
  ].filter(item=>item.value>0);
  const forecast=[...daily.slice(-14).map(item=>({label:item.label,actual:item.revenue,forecast:null as number|null,lower:0,band:0})),...data.forecast.points.map(item=>({label:shortDay(item.day),actual:null as number|null,forecast:Number(item.forecast),lower:Number(item.lower),band:Number(item.upper)-Number(item.lower)}))];
  if(data.forecast.available&&forecast.length>data.forecast.points.length){const joint=forecast[forecast.length-data.forecast.points.length-1];joint.forecast=joint.actual;}
  const outcomesReady=data.available_metrics.includes("appointments_no_show")&&data.available_metrics.includes("appointments_cancelled");
  const averageCheck=sales.appointments_completed?Number(dashboard.finance.revenue_accrual)/sales.appointments_completed:null;
  const recovered=sales.appointments_no_show*noShowRecovery/100+sales.appointments_cancelled*cancelRecovery/100;
  const uplift=averageCheck===null?null:recovered*averageCheck;
  const scenario=[{name:"Текущая выручка",value:Number(dashboard.finance.revenue_accrual),fill:"#BFC9C3"},{name:"Сценарий",value:Number(dashboard.finance.revenue_accrual)+(uplift||0),fill:"#2F725B"}];

  return <section><div className="section-title"><div><h2>Четыре уровня аналитики</h2><p>Факт → причины → прогноз → управленческий сценарий</p></div></div><div className="analytics-board">
    <article className="panel analytics-card analytics-descriptive"><div className="analytics-card-head"><div><span className="analytics-index">01 · DESCRIPTIVE</span><h2>Что произошло</h2><p>Начисления, оплаты и операционные расходы по дням</p></div><strong>{money(daily.reduce((sum,item)=>sum+item.revenue,0))}</strong></div><ResponsiveContainer width="100%" height={300}><AreaChart data={daily}><CartesianGrid strokeDasharray="3 3" vertical={false}/><XAxis dataKey="label" minTickGap={28}/><YAxis tickFormatter={value=>`${Math.round(Number(value)/1000000)}м`}/><Tooltip formatter={value=>money(Number(value))}/><Legend/><Area type="monotone" dataKey="revenue" name="Начислено" stroke="#2F725B" fill="#DDECE5" strokeWidth={2.5}/><Area type="monotone" dataKey="payment" name="Оплачено" stroke="#4B88A2" fill="transparent" strokeWidth={2}/><Area type="monotone" dataKey="expenses" name="Операционные расходы" stroke="#C87555" fill="transparent" strokeWidth={2}/></AreaChart></ResponsiveContainer><div className="descriptive-stats"><span>Среднее за день<strong>{money(average)}</strong></span><span>Медиана<strong>{money(median)}</strong></span><span>Разброс min–max<strong>{money(spread)}</strong></span><span>Дней с выручкой<strong>{daily.filter(item=>item.revenue>0).length} из {daily.length}</strong></span></div></article>
    <article className="panel analytics-card analytics-diagnostic"><div className="analytics-card-head"><div><span className="analytics-index">02 · DIAGNOSTIC</span><h2>Почему меняется результат</h2><p>Исходы записей и дни недели с потерями</p></div></div><div className="diagnostic-grid"><div className="status-donut"><ResponsiveContainer width="100%" height={235}><PieChart><Pie data={statusData} dataKey="value" nameKey="name" innerRadius={55} outerRadius={84}>{statusData.map(item=><Cell key={item.name} fill={item.color}/>)}</Pie><Tooltip/></PieChart></ResponsiveContainer><div><strong>{sales.appointments_total}</strong><span>всего записей</span></div></div><ResponsiveContainer width="100%" height={235}><BarChart data={data.weekdays}><CartesianGrid strokeDasharray="3 3" vertical={false}/><XAxis dataKey="weekday"/><YAxis allowDecimals={false}/><Tooltip/><Legend/><Bar dataKey="completed" name="Проведены" stackId="a" fill="#2F725B"/><Bar dataKey="cancelled" name="Отмены" stackId="a" fill="#E39B47"/><Bar dataKey="no_show" name="Неявки" stackId="a" fill="#C85C5C"/></BarChart></ResponsiveContainer></div>{!outcomesReady&&<p className="analytics-data-warning">По этому фильтру 1С пока не передаёт отдельные отмены и неявки. Нули не считаются подтверждённым отсутствием потерь.</p>}</article>
    <article className="panel analytics-card analytics-predictive"><div className="analytics-card-head"><div><span className="analytics-index">03 · PREDICTIVE</span><h2>Что вероятно будет дальше</h2><p>7-дневный тренд с диапазоном неопределённости</p></div>{data.forecast.r_squared!==null&&<span className="model-score">R² {Number(data.forecast.r_squared).toFixed(2)}<small>качество тренда</small></span>}</div>{data.forecast.available?<ResponsiveContainer width="100%" height={280}><ComposedChart data={forecast}><CartesianGrid strokeDasharray="3 3" vertical={false}/><XAxis dataKey="label"/><YAxis tickFormatter={value=>`${Math.round(Number(value)/1000000)}м`}/><Tooltip formatter={value=>money(Number(value))}/><Area dataKey="lower" stackId="c" stroke="none" fill="transparent"/><Area dataKey="band" stackId="c" name="Диапазон" stroke="none" fill="#91B9AA" fillOpacity={.28}/><Line dataKey="actual" name="Факт" stroke="#1F332B" strokeWidth={2.5} dot={false}/><Line dataKey="forecast" name="Прогноз" stroke="#2F725B" strokeWidth={2.5} strokeDasharray="7 5"/></ComposedChart></ResponsiveContainer>:<div className="analytics-empty">{data.forecast.reason}</div>}<p className="analytics-footnote">Статистический тренд, не финансовый план. Обучение: {data.forecast.training_days} дней.</p></article>
    <article className="panel analytics-card analytics-prescriptive"><div className="analytics-card-head"><div><span className="analytics-index">04 · PRESCRIPTIVE</span><h2>Что можно сделать</h2><p>What-if сценарий работы с расписанием</p></div><strong className="scenario-uplift">{!outcomesReady?"Нет данных":`+${uplift===null?"—":money(uplift)}`}</strong></div>{outcomesReady?<div className="scenario-grid"><div className="scenario-controls"><label><span>Вернуть неявок <b>{noShowRecovery}%</b></span><input type="range" min="0" max="100" step="5" value={noShowRecovery} onChange={e=>setNoShowRecovery(Number(e.target.value))}/></label><label><span>Вернуть отмен <b>{cancelRecovery}%</b></span><input type="range" min="0" max="100" step="5" value={cancelRecovery} onChange={e=>setCancelRecovery(Number(e.target.value))}/></label><div className="scenario-result"><span>Дополнительные приёмы</span><strong>≈ {recovered.toFixed(1)}</strong><small>по среднему чеку</small></div></div><ResponsiveContainer width="100%" height={230}><BarChart data={scenario} layout="vertical"><XAxis type="number" tickFormatter={value=>`${Math.round(Number(value)/1000000)}м`}/><YAxis type="category" dataKey="name" width={118}/><Tooltip formatter={value=>money(Number(value))}/><Bar dataKey="value" radius={[0,7,7,0]}>{scenario.map(item=><Cell key={item.name} fill={item.fill}/>)}</Bar></BarChart></ResponsiveContainer></div>:<div className="analytics-empty">Нужна разбивка отмен и неявок из 1С</div>}<p className="analytics-footnote">Это потенциал, а не обещание результата.</p></article>
    <p className="analytics-source">{data.source_note}</p>
  </div></section>;
}
