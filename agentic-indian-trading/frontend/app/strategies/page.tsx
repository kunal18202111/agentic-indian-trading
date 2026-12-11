"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { send } from "@/services/api";
import { Badge, Card, Err, Page, Table } from "@/components/ui";

export default function Strategies() {
  const s = useApi<any[]>("/api/strategies", 10000);
  const perf = useApi("/api/performance?period=all", 15000);
  const [msg, setMsg] = useState("");
  const act = async (path: string) => { try { setMsg(JSON.stringify(await send(path, "POST"))); s.reload(); } catch (e: any) { setMsg(e.message); } };
  return (
    <Page title="Strategy Performance & Validation" sub="A strategy is eligible for live use only after it passes the backtest gate AND you approve it. Failed re-validation revokes approval.">
      <Err error={s.error} />
      {msg && <div className="rounded-md border border-line p-2 text-sm text-slate-300">{msg}</div>}
      {(s.data ?? []).map((st) => { const v = st.validation; return (
        <Card key={st.name} title={st.name} right={<div className="flex items-center gap-2">
          <Badge color={st.validated ? "green" : "amber"}>{st.validated ? "validated" : "not validated"}</Badge><Badge color={st.approved ? "green" : "slate"}>{st.approved ? "approved" : "not approved"}</Badge>
          <button className="btn" onClick={() => act(`/api/strategies/${st.name}/backtest`)}>Run backtest</button>
          <button className="btn" disabled={!st.validated} onClick={() => act(`/api/strategies/${st.name}/${st.approved ? "revoke" : "approve"}`)}>{st.approved ? "Revoke" : "Approve for live"}</button></div>}>
          <p className="mb-2 whitespace-pre-line text-xs text-slate-400">{st.description}</p>
          {v ? <><div className="grid grid-cols-2 gap-x-6 text-sm md:grid-cols-4">
            <div>Trades <b>{v.overall.trades}</b></div><div>Net <b>₹{v.overall.net_pnl}</b></div><div>PF <b>{v.overall.profit_factor}</b></div><div>Win rate <b>{v.overall.win_rate}%</b></div>
            <div>Sharpe <b>{v.overall.sharpe}</b></div><div>Sortino <b>{v.overall.sortino}</b></div><div>Max DD <b>{v.overall.max_drawdown_pct}%</b></div><div>Costs <b>₹{v.overall.charges}</b></div>
            <div>Random baseline <b>₹{v.random_baseline_net_mean}</b></div><div>2× slippage net <b>₹{v.stress_2x_slippage.net_pnl}</b></div><div>NIFTY buy&hold <b>{v.benchmark_buy_and_hold_pct}%</b></div><div>Validated {st.validated_at?.slice(0, 10)}</div></div>
            <ul className="mt-2 text-sm">{Object.entries(v.checks).map(([k, ok]) => <li key={k}>{ok ? "✅" : "❌"} {k}</li>)}</ul>
            <Table cols={["Window", "Trades", "Net", "PF", "Win %"]} rows={v.windows.map((w: any) => [`${w.from} → ${w.to}`, w.trades, w.net_pnl, w.profit_factor, w.win_rate])} />
            <ul className="mt-2 list-disc pl-5 text-xs text-amber-400">{v.caveats.map((c: string) => <li key={c}>{c}</li>)}</ul></>
            : <div className="text-sm text-slate-500">Not validated yet. Click "Run backtest" (takes a few minutes; uses your live-feed history).</div>}
        </Card>); })}
      <Card title="Live/paper results by strategy"><Table cols={["Strategy", "Trades", "Net", "Win %", "PF", "Expectancy"]}
        rows={Object.entries(perf.data?.by_strategy ?? {}).map(([k, m]: any) => [k, m.trades, m.net_pnl, m.win_rate, m.profit_factor ?? "-", m.expectancy])} empty="No closed trades yet" /></Card>
    </Page>
  );
}
