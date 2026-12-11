"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { Card, Err, Page, Stat, Table, inr, tone } from "@/components/ui";

export default function History() {
  const [period, setPeriod] = useState("all");
  const t = useApi<any[]>("/api/trades?limit=500", 10000);
  const p = useApi(`/api/performance?period=${period}`, 15000);
  const o = p.data?.overall;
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
    </Page>
  );
}
