"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { Card, Err, Page, Stat, Table, fmtIST, inr, tone } from "@/components/ui";

export default function History() {
  const [period, setPeriod] = useState("all");
  const t = useApi<any[]>("/api/trades?limit=500", 10000);
  const p = useApi(`/api/performance?period=${period}`, 15000);
  const o = p.data?.overall;
  const op = useApi<any>("/api/options", 10000);
  return (
    <Page title="Trade History" sub="The trading journal: entry/exit reasons, charges, gross and net P&L for every closed trade.">
      <Err error={t.error || p.error} />
      <div className="flex gap-2">{["day", "week", "month", "all"].map((x) => <button key={x} className={`btn ${x === period ? "bg-slate-700" : ""}`} onClick={() => setPeriod(x)}>{x}</button>)}</div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Trades" value={o?.trades ?? 0} /><Stat label="Net P&L" value={inr(o?.net_pnl, 2)} cls={tone(o?.net_pnl)} /><Stat label="Charges" value={inr(o?.charges, 2)} />
        <Stat label="Win rate" value={`${o?.win_rate ?? 0}%`} /><Stat label="Profit factor" value={o?.profit_factor ?? "-"} /><Stat label="Max DD" value={inr(o?.max_drawdown)} />
      </div>
      <Card><Table cols={["Exit time", "Mode", "Symbol", "Strategy", "Qty", "Entry", "Exit", "Gross", "Charges", "Net", "Exit reason", "Entry reason"]}
        rows={(t.data ?? []).map((r) => [r.exit_ts.slice(0, 16).replace("T", " "), r.mode, r.symbol, r.strategy, r.qty, r.entry_price.toFixed(2), r.exit_price.toFixed(2),
          <span key="g" className={tone(r.gross_pnl)}>{r.gross_pnl.toFixed(2)}</span>, r.charges.toFixed(2), <b key="n" className={tone(r.net_pnl)}>{r.net_pnl.toFixed(2)}</b>, r.exit_reason,
          <span key="e" className="text-xs text-slate-400">{r.entry_reason}</span>])} empty="No closed trades yet" /></Card>
      <Card title={`Options & strategies journal (paper, model-priced) · all-time realised ${inr(op.data?.stats?.net_pnl, 0)} · shown with dates`}>
        <Table cols={["Closed (IST)", "Contract", "Entry", "Exit", "Charges", "Net", "Exit reason", "Entry reason"]}
          rows={[...(op.data?.trades ?? [])].sort((a: any, b: any) => String(b.exit_ts).localeCompare(String(a.exit_ts))).map((x: any) => [fmtIST(x.exit_ts),
            x.side === "STRAT" ? `STRATEGY ${x.kind} ${x.index}` : `${x.side ?? "BUY"} ${x.index} ${x.strike} ${x.kind} x${x.lots}`, x.entry_premium ?? "-", x.exit_premium ?? "-", inr(x.charges, 0),
            <span key="n" className={tone(x.net_pnl)}>{inr(x.net_pnl, 0)}</span>, x.exit_reason, <span key="r" className="text-xs text-slate-400">{x.reason ?? ""}</span>])} empty="No closed option trades yet" />
      </Card>
    </Page>
  );
}
