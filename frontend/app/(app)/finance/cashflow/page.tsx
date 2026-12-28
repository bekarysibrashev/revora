"use client";
import { useQuery } from "@tanstack/react-query"; import { api } from "@/shared/api-client"; import { AsOf, DataState, DateFilters, Metric, PageHeader, money, queryString, useFilters } from "@/shared/ui";
type Statement = { opening:string; inflow:string; outflow:string; closing:string; data_as_of:string };
const amount = (value: string) => new Intl.NumberFormat("ru-RU", {
  style: "currency", currency: "KZT", minimumFractionDigits: 2, maximumFractionDigits: 2,
}).format(Number(value));

function Ledger({ data }: { data?: Statement | null }) {
  return <section className="panel">
    <h2>Ведомость по денежным средствам · 1С</h2>
    {data ? <>
      <p>Все движения, включая внутренние переводы. Списания по ведомости нельзя считать расходами для расчёта прибыли.</p>
      <div className="metric-grid">
        <Metric label="Остаток на начало" value={amount(data.opening)} />
        <Metric label="Приход" value={amount(data.inflow)} tone="good" />
        <Metric label="Расход" value={amount(data.outflow)} tone="bad" />
        <Metric label="Остаток на конец" value={amount(data.closing)} />
      </div>
      <AsOf value={data.data_as_of} />
    </> : <p>За выбранный период нет полной ведомости с проверенными остатками. Попробуйте выбрать завершённые дни.</p>}
  </section>;
}

type Cash={ledger?:Statement|null;inflow:string;outflow:string;net_cash_flow:string;closing_balance:string|null;cashflow_is_complete:boolean;meta:{data_as_of:string|null}};
export default function CashPage(){const {filters}=useFilters(),q=queryString(filters),d=useQuery({queryKey:["cash",q],queryFn:()=>api<Cash>(`/finance/cashflow?${q}`)});return <><PageHeader title="Движение денег" subtitle="Фактические поступления и известные списания" action={<DateFilters/>}/><DataState loading={d.isLoading} error={d.error}>{d.data&&<><Ledger data={d.data.ledger}/><h2>Поступления и известные списания</h2><section className="metric-grid"><Metric label="Поступления" value={money(d.data.inflow)} tone="good"/><Metric label={d.data.cashflow_is_complete?"Списания":"Известные списания"} value={money(d.data.outflow)} tone="bad"/><Metric label={d.data.cashflow_is_complete?"Чистый поток":"Поток по доступным данным"} value={money(d.data.net_cash_flow)} tone={Number(d.data.net_cash_flow)>=0?"good":"bad"}/><Metric label="Остаток" value={d.data.closing_balance == null ? "—" : money(d.data.closing_balance)}/></section>{!d.data.cashflow_is_complete&&<div className="error-box">В списания включены только подтверждённые закупки и выплаты зарплаты. Для сверки всех движений используйте ведомость выше.</div>}<section className="panel flow-visual"><h2>Баланс доступных денежных потоков</h2><div><span style={{width:`${Math.min(100,Math.max(8,Number(d.data.inflow)/(Math.max(Number(d.data.inflow),Number(d.data.outflow),1))*100))}%`}}>Поступления {money(d.data.inflow)}</span></div><div className="out"><span style={{width:`${Math.min(100,Math.max(8,Number(d.data.outflow)/(Math.max(Number(d.data.inflow),Number(d.data.outflow),1))*100))}%`}}>Известные списания {money(d.data.outflow)}</span></div></section><AsOf value={d.data.meta.data_as_of}/></>}</DataState></>}
