"use client";
import { useApi } from "@/hooks/useApi";
import { useLive } from "@/hooks/useLive";
import { Card, Err, Flash, Page, Stat, Table, inr, pct, tone, useNow } from "@/components/ui";
import { Spark } from "@/components/Spark";
import { AutopilotCard } from "@/components/AutopilotCard";

export default function Overview() {
  const { live } = useLive();
  const nowMs = useNow(1000);
  const ageOf = (ts: string) => Math.max(0, (nowMs - new Date(ts).getTime()) / 1000);
  const perf = useApi("/api/performance?period=all", 10000);
  const eq = useApi<any[]>("/api/equity", 15000);
  const st = live?.status, o = perf.data?.overall;
  return (
    <Page title="Dashboard Overview" sub="Mode, capital and performance at a glance. Figures marked simulated/delayed are not real-time exchange data.">
      <Err error={perf.error} />
      <AutopilotCard />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Total capital" value={inr(st?.capital)} sub={`equity ${inr(st?.equity)}`} />
        <Stat label="Available cash" value={inr(st?.cash)} />
        <Stat label="Invested (stocks)" value={inr(st?.invested)} sub={`${st?.open_positions ?? 0} stock position(s) · options margin ${inr(st?.options?.margin_used, 0)}`} />
        <Stat label="TOTAL P&L today (all books)" value={inr(st?.total_today_pnl, 2)} cls={tone(st?.total_today_pnl)} sub={`equity ${inr(st?.today_pnl, 0)} + options ${inr(st?.options?.today, 0)} (realised + open, net if closed now)`} />
        <Stat label="Equity book today" value={inr(st?.today_pnl, 2)} cls={tone(st?.today_pnl)} sub={`week ${inr(st?.week_pnl, 2)} · stocks only`} />
        <Stat label="Options book today" value={inr(st?.options?.today, 2)} cls={tone(st?.options?.today)} sub={`realised ${inr(st?.options?.realised_today, 0)} · open ${inr(st?.options?.unrealised, 0)} · ${st?.options?.open_positions ?? 0} position(s), ${st?.options?.open_strategies ?? 0} strategy`} />
        <Stat label="Equity net P&L (all time)" value={inr(o?.net_pnl, 2)} cls={tone(o?.net_pnl)} sub={`charges ${inr(o?.charges, 2)} · stocks only; options all-time ${inr(st?.options?.realised_all, 0)}`} />
        <Stat label="Win rate" value={o ? `${o.win_rate}%` : "-"} sub={`${o?.trades ?? 0} trades, PF ${o?.profit_factor ?? "-"}`} />
        <Stat label="Max drawdown" value={inr(o?.max_drawdown, 0)} />
        <Stat label="Expectancy / trade" value={inr(o?.expectancy, 2)} cls={tone(o?.expectancy)} />
      </div>
      <Card title="Equity curve"><Spark values={(eq.data ?? []).map((r) => r.equity)} /></Card>
      <Card title="Live prices (every tick)">
        <Table cols={["Symbol", "Last price", "Change", "Quote time", "Quote age"]}
          rows={Object.entries(live?.prices ?? {}).map(([sym, q]: any) => [sym,
            <Flash key="p" value={q.ltp}>{q.ltp.toFixed(2)}</Flash>,
            <span key="c" className={tone(q.chg)}>{pct(q.chg)}</span>,
            new Date(q.ts).toLocaleTimeString("en-IN"),
            <span key="a" className={ageOf(q.ts) > 15 ? "text-down" : ageOf(q.ts) > 5 ? "text-amber-300" : "text-slate-400"} title="Seconds since the exchange time stamped on this quote (the free Yahoo feed is slower for less-traded stocks)">{ageOf(q.ts).toFixed(0)}s</span>])} empty="Prices appear during market hours (09:15-15:30 IST)" />
      </Card>
      <Card title="Open positions">
        <Table cols={["Symbol", "Strategy", "Qty", "Entry", "LTP", "Stop", "Target", "Unrealised"]}
          rows={(live?.positions ?? []).map((p: any) => [p.symbol, p.strategy, p.qty, p.entry.toFixed(2), p.last_price.toFixed(2),
            p.stop.toFixed(2), p.target.toFixed(2), <span key="u" className={tone(p.unrealised)}>{inr(p.unrealised, 2)}</span>])} empty="No open positions" />
      </Card>
      <Card title="Last decision cycle">
        <div className="text-sm text-slate-400">{live?.last_cycle?.at ? `${live.last_cycle.at} · regime ${live.last_cycle.regime} · ${live.last_cycle.data_source}` : "No cycle has run yet (runs every 5 minutes during market hours)."}</div>
        <ul className="mt-2 text-sm">{(live?.last_cycle?.decisions ?? []).map((d: any, i: number) => (
          <li key={i}><b>{d.action}</b> {d.symbol} {d.strategy} — {d.reasoning}</li>))}</ul>
      </Card>
    </Page>
  );
}
