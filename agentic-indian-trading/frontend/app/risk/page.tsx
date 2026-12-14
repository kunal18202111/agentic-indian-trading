"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { send } from "@/services/api";
import { Badge, Card, Err, Page, Stat, inr, tone } from "@/components/ui";

function Bar({ used, max, label }: { used: number; max: number; label: string }) {
  const p = Math.min(100, Math.max(0, (used / (max || 1)) * 100));
  return (<div><div className="mb-1 flex justify-between text-xs text-slate-400"><span>{label}</span><span>{inr(used)} / {inr(max)}</span></div>
    <div className="h-2 rounded bg-slate-800"><div className={`h-2 rounded ${p > 80 ? "bg-down" : p > 50 ? "bg-warn" : "bg-up"}`} style={{ width: `${p}%` }} /></div></div>);
}
export default function Risk() {
  const r = useApi("/api/risk", 4000);
  const d = r.data;
  const op = useApi<any>("/api/options", 3000);
  const oc = op.data?.config, ot = op.data?.totals;
  const [msg, setMsg] = useState("");
  const release = async () => { try { setMsg(JSON.stringify(await send("/api/kill/release", "POST"))); r.reload(); } catch (e: any) { setMsg(e.message); } };
  return (
    <Page title="Risk Management" sub="Limits are enforced by the deterministic risk engine; the AI cannot override a rejection.">
      <Err error={r.error} />
      {msg && <div className="rounded-md border border-line p-2 text-sm">{msg}</div>}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Daily loss limit" value={inr(d?.daily_loss_limit)} sub={`remaining budget ${inr(d?.remaining_risk_budget)}`} />
        <Stat label="Today P&L" value={inr(d?.today_pnl, 2)} cls={tone(d?.today_pnl)} />
        <Stat label="Drawdown" value={`${d?.drawdown_pct ?? 0}%`} sub={`limit ${d?.max_drawdown_pct}%`} />
        <Stat label="Positions" value={`${d?.positions ?? 0} / ${d?.max_positions ?? 0}`} />
      </div>
      <Card title="Budgets"><div className="space-y-3">
        <Bar used={d?.exposure ?? 0} max={d?.max_deployment ?? 1} label="Capital deployed vs maximum deployment" />
        <Bar used={Math.max(0, -(d?.today_pnl ?? 0))} max={d?.daily_loss_limit ?? 1} label="Daily loss used" />
        <Bar used={Math.max(0, -(d?.week_pnl ?? 0))} max={d?.weekly_loss_limit ?? 1} label="Weekly loss used" /></div></Card>
      <Card title="Options book risk (separate limits from the equity book above)">
        <div className="space-y-3">
          <Bar used={Math.max(0, -(ot?.today ?? 0))} max={oc?.daily_loss_rs ?? 1} label="Options loss today (realised + open) vs daily limit" />
          <Bar used={ot?.margin_used ?? 0} max={((oc?.capital_rs ?? 0) * (oc?.max_margin_pct ?? 0)) / 100 || 1} label="Margin / premium in use vs margin budget" />
          <div className="text-xs text-slate-400">Entries today {ot?.trades_today ?? 0} / {oc?.max_trades_per_day ?? "-"} · open {ot?.open_positions ?? 0} position(s) + {ot?.open_strategies ?? 0} strateg. (max {oc?.max_open ?? "-"} / {oc?.max_packages ?? "-"}) · per-trade loss cap {inr(oc?.max_loss_rs)}</div>
        </div>
      </Card>
      <Card title="Kill switch & halts">
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span>Kill switch: {d?.kill_switch ? <Badge color="red">ENGAGED</Badge> : <Badge color="green">clear</Badge>}</span>
          <span>Trading halt: {d?.halted ? <Badge color="amber">ACTIVE</Badge> : <Badge color="green">none</Badge>}</span>
          <span>Uncertain orders: <b>{d?.uncertain_orders ?? 0}</b></span>
          {d?.kill_switch && <button className="btn" onClick={release}>Release kill switch (PIN)</button>}</div>
        {d?.reconcile_issue && <div className="mt-2 text-sm text-red-400">{d.reconcile_issue}</div>}
        <p className="mt-2 text-xs text-slate-500">The EMERGENCY STOP button in the header works without a PIN. Releasing needs the owner PIN and leaves the mode at RESEARCH.</p></Card>
    </Page>
  );
}
