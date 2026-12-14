"use client";
import { useState } from "react";
import { send } from "@/services/api";
import { useApi } from "@/hooks/useApi";
import { useLive } from "@/hooks/useLive";
import { Badge, Card, Err, Page, Table, inr, tone } from "@/components/ui";

export default function Positions() {
  const { live } = useLive();
  const p = useApi("/api/positions", 3000);
  const op = useApi<any>("/api/options", 2000);
  const [sym, setSym] = useState("SUNPHARMA"), [qty, setQty] = useState(10), [msg, setMsg] = useState("");
  const act = async (fn: () => Promise<any>) => { try { const r = await fn(); setMsg(JSON.stringify(r)); p.reload?.(); } catch (e: any) { setMsg(String(e.message ?? e)); } };
  return (
    <Page title="Active Positions" sub="Internal positions, reconciled against the broker. All positions are intraday and squared off before 15:10.">
      <Err error={p.error} />
      {p.data?.reconcile_issue && <div className="rounded-md border border-red-800 bg-red-950/50 p-3 text-sm text-red-300">RECONCILIATION MISMATCH: {p.data.reconcile_issue}. New entries are halted until resolved.</div>}
      <Card title="Paper demo trade (simulated money, PAPER mode only)">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <input className="input w-32" value={sym} onChange={(e) => setSym(e.target.value.toUpperCase())} />
          <input className="input w-20" type="number" value={qty} onChange={(e) => setQty(Number(e.target.value))} />
          <button className="btn" onClick={() => act(() => send("/api/paper/demo-buy", "POST", { symbol: sym, qty }))}>Paper BUY</button>
          <span className="text-xs text-slate-500">stop -0.3% · target +0.5% · asks for the owner PIN the first time · excluded from validation stats</span>
        </div>
        {msg && <div className="mt-2 break-all text-xs text-slate-400">{msg}</div>}
      </Card>
      <Card title={`Agent positions (${p.data?.mode ?? ""})`}>
        <Table cols={["Symbol", "Strategy", "Qty", "Entry", "LTP", "Stop", "Target", "Unrealised", "Entered", "Why", ""]}
          rows={(live?.positions ?? p.data?.positions ?? []).map((x: any) => [x.symbol, x.strategy, x.qty, x.entry.toFixed(2), x.last_price.toFixed(2), x.stop.toFixed(2),
            x.target.toFixed(2), <span key="u" className={tone(x.unrealised)}>{inr(x.unrealised, 2)}</span>, x.entry_ts?.slice(11, 19), <span key="w" className="text-xs text-slate-400">{x.entry_reason}</span>, <button key="s" className="btn" onClick={() => act(() => send(`/api/paper/sell/${x.symbol}`, "POST"))}>Sell now</button>])} empty="No open positions" />
      </Card>
      <Card title={`Option positions & strategies (paper) · net if closed now ${inr(op.data?.totals?.unrealised, 0)} · manage on the Options / F&O pages`}>
        <Table cols={["Type", "Contract", "Qty", "Entry", "Mark (mid)", "Stop", "Target", "Net P&L if closed now", "Margin"]}
          rows={[...(op.data?.positions ?? []).map((x: any) => [x.side === "SELL" ? "SHORT option" : "LONG option", `${x.index} ${x.strike} ${x.kind} exp ${x.expiry}`, x.lots * x.lot, x.entry_premium, x.last_premium, x.stop, x.target,
            <span key="u" className={tone(x.unrealised)}>{inr(x.unrealised, 0)}</span>, inr(x.margin, 0)]),
            ...(op.data?.packages ?? []).map((x: any) => ["Strategy " + x.label, x.legs.map((l: any) => `${l.side[0]} ${l.kind === "FUT" ? "FUT" : l.strike + l.kind}`).join(" · "), x.legs.length + " legs", "-", "-", inr(x.stop_pnl, 0), inr(x.target_pnl, 0),
              <span key="u" className={tone(x.unrealised)}>{inr(x.unrealised, 0)}</span>, inr(x.margin, 0)])]}
          empty="No open option positions or strategies" />
      </Card>
      <Card title="Broker positions"><Table cols={["Symbol", "Qty", "Avg", "Last", "P&L", "Product"]}
        rows={(p.data?.broker_positions ?? []).map((x: any) => [x.symbol ?? x.error, x.qty, x.avg_price?.toFixed(2), x.last_price?.toFixed(2), <span key="p" className={tone(x.pnl)}>{inr(x.pnl, 2)}</span>, x.product])} empty="No broker connected in this mode (or flat)" /></Card>
    </Page>
  );
}
