"use client";
import { useQuery } from "@tanstack/react-query"; import { api } from "@/shared/api-client"; import { AsOf, DataState, DateFilters, Metric, PageHeader, money, queryString, useFilters } from "@/shared/ui";
type Amounts = { opening:string; inflow:string; outflow:string; closing:string };
type Statement = Amounts & {
  data_as_of:string;
  units?: (Amounts & {label:string; mapped:boolean})[] | null;
};
const amount = (value: string) => new Intl.NumberFormat("ru-RU", {
  style: "currency", currency: "KZT", minimumFractionDigits: 2, maximumFractionDigits: 2,
}).format(Number(value));

function Ledger({ data, all }: { data?: Statement | null; all:boolean }) {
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
      {all && (data.units?.length ? <>
        <h3>Подразделения по данным 1С</h3>
        <div style={{overflowX:"auto"}}>
          <table style={{width:"100%", whiteSpace:"nowrap", textAlign:"right", fontVariantNumeric:"tabular-nums"}}>
            <thead><tr><th style={{textAlign:"left"}}>Подразделение</th><th>На начало</th><th>Приход</th><th>Расход</th><th>На конец</th></tr></thead>
            <tbody>{data.units.map((unit,i) => <tr key={i}>
              <th scope="row" style={{textAlign:"left"}}>{unit.label}{!unit.mapped && <small> · вне списка филиалов</small>}</th>
              {(["opening","inflow","outflow","closing"] as const).map(k =>
                <td key={k} style={{padding:"8px",textAlign:"right"}}>{amount(unit[k])}</td>)}
            </tr>)}</tbody>
          </table>
        </div>
        {data.units.some(u=>!u.mapped) && <p>Общий остаток включает подразделения 1С, которые нельзя выбрать в фильтре филиалов.</p>}
      </> : <p>Нет полной разбивки по подразделениям за этот период. Показан общий итог 1С.</p>)}
      <p className="as-of">Дата загрузки используемого отчёта — {new Date(data.data_as_of).toLocaleString("ru-RU")}. При повторной загрузке идентичного отчёта дата сохраняется.</p>
    </> : <p>За выбранный период нет полной ведомости с проверенными остатками. Попробуйте выбрать завершённые дни.</p>}
  </section>;
}

type Cash={ledger?:Statement|null;inflow:string;outflow:string;net_cash_flow:string;closing_balance:string|null;cashflow_is_complete:boolean;meta:{data_as_of:string|null}};
export default function CashPage(){const {filters}=useFilters(),q=queryString(filters),d=useQuery({queryKey:["cash",q],queryFn:()=>api<Cash>(`/finance/cashflow?${q}`)});return <><PageHeader title="Движение денег" subtitle="Фактические поступления и известные списания" action={<DateFilters/>}/><DataState loading={d.isLoading} error={d.error}>{d.data&&<><Ledger data={d.data.ledger} all={!filters.branch_id}/><h2>Поступления и известные списания</h2><section className="metric-grid"><Metric label="Поступления" value={money(d.data.inflow)} tone="good"/><Metric label={d.data.cashflow_is_complete?"Списания":"Известные списания"} value={money(d.data.outflow)} tone="bad"/><Metric label={d.data.cashflow_is_complete?"Чистый поток":"Поток по доступным данным"} value={money(d.data.net_cash_flow)} tone={Number(d.data.net_cash_flow)>=0?"good":"bad"}/><Metric label="Остаток" value={d.data.closing_balance == null ? "—" : money(d.data.closing_balance)}/></section>{!d.data.cashflow_is_complete&&<div className="error-box">В списания включены только подтверждённые закупки и выплаты зарплаты. Для сверки всех движений используйте ведомость выше.</div>}<section className="panel flow-visual"><h2>Баланс доступных денежных потоков</h2><div><span style={{width:`${Math.min(100,Math.max(8,Number(d.data.inflow)/(Math.max(Number(d.data.inflow),Number(d.data.outflow),1))*100))}%`}}>Поступления {money(d.data.inflow)}</span></div><div className="out"><span style={{width:`${Math.min(100,Math.max(8,Number(d.data.outflow)/(Math.max(Number(d.data.inflow),Number(d.data.outflow),1))*100))}%`}}>Известные списания {money(d.data.outflow)}</span></div></section><AsOf value={d.data.meta.data_as_of}/></>}</DataState></>}
