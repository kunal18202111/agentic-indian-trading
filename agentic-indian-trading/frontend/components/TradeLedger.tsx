"use client";
import React, { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, fmtIST, inr, tone } from "@/components/ui";
import { ReviewView, reviewIdOf } from "@/components/HandReview";

type Row = {
  key: string; kind: "OPTION" | "STOCK"; open: boolean; ts: string; exitTs?: string; name: string; dir: "LONG" | "SHORT";
  qty: number; entry: number | null; now: number | null; stop?: number | null; target?: number | null; pnl: number;
  invested: number; why: string; exitWhy?: string; strategy?: string; symbol: string;
};

const istDay = (d = new Date()) => d.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const hold = (a?: string, b?: string) => {
  if (!a || !b) return "";
  const m = Math.max(0, Math.round((new Date(b).getTime() - new Date(a).getTime()) / 60000));
  return m < 60 ? `${m}m` : `${Math.floor(m / 60)}h ${m % 60}m`;
};
const f2 = (n: any) => (n == null ? "-" : Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 }));

/** Every trade the system took: open ones with live P&L, closed ones with the result. Options and stocks together.
 *  `symbol` narrows it to one symbol (a stock, or NIFTY / BANKNIFTY for their options). */
export function TradeLedger({ symbol, title, defaultAll = false }: { symbol?: string; title?: string; defaultAll?: boolean }) {
  const op = useApi<any>("/api/options", 3000);
  const pos = useApi<any>("/api/positions", 3000);
  const tr = useApi<any>("/api/trades", 10000);
  const [all, setAll] = useState(defaultAll);
  const [openRv, setOpenRv] = useState<string | null>(null);
  const today = istDay();

  const rows: Row[] = [];
  for (const p of op.data?.positions ?? []) {
    const pnl = p.unrealised ?? ((p.last_premium - p.entry_premium) * p.lot * p.lots * (p.side === "SELL" ? -1 : 1) - (p.entry_charges ?? 0));
    rows.push({ key: `op-${p.index}-${p.entry_ts}`, kind: "OPTION", open: true, ts: p.entry_ts, symbol: p.index,
      name: `${p.index} ${p.strike} ${p.kind}`, dir: p.side === "SELL" ? "SHORT" : "LONG", qty: p.lot * p.lots,
      entry: p.entry_premium, now: p.last_premium, stop: p.stop, target: p.target, pnl, invested: p.margin ?? p.entry_premium * p.lot * p.lots, why: p.reason ?? "" });
  }
  for (const t of op.data?.trades ?? []) {
    rows.push({ key: `oc-${t.index}-${t.entry_ts}`, kind: "OPTION", open: false, ts: t.entry_ts, exitTs: t.exit_ts, symbol: t.index,
      name: t.side === "STRAT" ? `STRATEGY ${t.kind} ${t.index}` : `${t.index} ${t.strike} ${t.kind}`, dir: t.side === "SELL" ? "SHORT" : "LONG",
      qty: (t.lot ?? 1) * (t.lots ?? 1), entry: t.entry_premium, now: t.exit_premium, stop: t.stop, target: t.target, pnl: t.net_pnl,
      invested: t.margin ?? (t.entry_premium ?? 0) * (t.lot ?? 1) * (t.lots ?? 1), why: t.reason ?? "", exitWhy: t.exit_reason });
  }
  for (const p of (Array.isArray(pos.data) ? pos.data : pos.data?.positions) ?? []) {
    rows.push({ key: `sp-${p.symbol}-${p.entry_ts}`, kind: "STOCK", open: true, ts: p.entry_ts, symbol: p.symbol, name: p.symbol,
      dir: p.side === "SHORT" ? "SHORT" : "LONG", qty: p.qty, entry: p.entry, now: p.last_price, stop: p.stop, target: p.target,
      pnl: p.unrealised ?? 0, invested: (p.entry ?? 0) * p.qty, why: p.entry_reason ?? "", strategy: p.strategy });
  }
  for (const t of (Array.isArray(tr.data) ? tr.data : tr.data?.trades) ?? []) {
    rows.push({ key: `sc-${t.id}`, kind: "STOCK", open: false, ts: t.entry_ts, exitTs: t.exit_ts, symbol: t.symbol, name: t.symbol,
      dir: t.side === "SHORT" ? "SHORT" : "LONG", qty: t.qty, entry: t.entry_price, now: t.exit_price, stop: t.stop, target: t.target,
      pnl: t.net_pnl, invested: (t.entry_price ?? 0) * t.qty, why: t.entry_reason ?? "", exitWhy: t.exit_reason, strategy: t.strategy });
  }
  const shown = rows
    .filter(r => (!symbol || r.symbol === symbol) && (all || String(r.ts).slice(0, 10) === today))
    .sort((a, b) => Number(b.open) - Number(a.open) || String(b.ts).localeCompare(String(a.ts)));

  const closed = shown.filter(r => !r.open), open = shown.filter(r => r.open);
  const realised = closed.reduce((s, r) => s + r.pnl, 0), unreal = open.reduce((s, r) => s + r.pnl, 0);
  const wins = closed.filter(r => r.pnl > 0).length, losses = closed.filter(r => r.pnl < 0).length;

  return (
    <Card title={title ?? (symbol ? `Trades taken in ${symbol}` : "Every trade taken (options + stocks)")}
      right={<button className="btn text-xs" onClick={() => setAll(!all)}>{all ? "show today only" : "show all days"}</button>}>
      <div className="mb-3 flex flex-wrap gap-x-6 gap-y-1 text-sm">
        <span>{shown.length} trade(s) {all ? "(all days)" : "today"}</span>
        <span>Invested now <b>{inr(open.reduce((a, r) => a + r.invested, 0), 0)}</b></span>
        <span>{open.length} open · <b className={tone(unreal)}>{inr(unreal, 0)}</b></span>
        <span>{closed.length} closed · <span className="text-up">{wins} won</span> / <span className="text-down">{losses} lost</span> · <b className={tone(realised)}>{inr(realised, 0)}</b></span>
        <span>Net <b className={tone(realised + unreal)}>{inr(realised + unreal, 0)}</b></span>
      </div>
      {shown.length === 0 ? <div className="py-4 text-center text-sm text-slate-500">
        No trade {symbol ? `in ${symbol} ` : ""}{all ? "yet" : "today"}. The engines enter only after their analysis passes; NO TRADE is a valid outcome.</div> : (
        <div className="overflow-x-auto"><table className="w-full text-sm">
          <thead><tr className="border-b border-line">{["Status", "Entered (IST)", "Trade", "Qty", "Invested", "Entry", "Now / exit", "Stop", "Target", "P&L", "Return", "Held"].map(c => <th key={c} className="th">{c}</th>)}</tr></thead>
          <tbody>{shown.map(r => (
            <React.Fragment key={r.key}>
              <tr className={`border-t border-line/50 ${r.open ? "bg-sky-950/20" : ""}`}>
                <td className="td">{r.open ? <Badge color="blue">OPEN</Badge> : <Badge color={r.pnl >= 0 ? "green" : "red"}>{r.pnl >= 0 ? "WON" : "LOST"}</Badge>}</td>
                <td className="td whitespace-nowrap">{fmtIST(r.ts)}</td>
                <td className="td"><Badge color={r.dir === "LONG" ? "green" : "red"}>{r.dir}</Badge> <b>{r.name}</b> <span className="text-xs text-slate-500">{r.kind === "OPTION" ? "option" : r.strategy ?? "stock"}</span></td>
                <td className="td tabular-nums">{r.qty}</td>
                <td className="td tabular-nums">{inr(r.invested, 0)}</td>
                <td className="td tabular-nums">{f2(r.entry)}</td>
                <td className="td tabular-nums">{f2(r.now)}</td>
                <td className="td tabular-nums text-slate-400">{f2(r.stop)}</td>
                <td className="td tabular-nums text-slate-400">{f2(r.target)}</td>
                <td className={`td tabular-nums font-semibold ${tone(r.pnl)}`}>{inr(r.pnl, 0)}</td>
                <td className={`td tabular-nums ${tone(r.pnl)}`}>{r.invested ? `${r.pnl >= 0 ? "+" : ""}${((r.pnl / r.invested) * 100).toFixed(2)}%` : "-"}</td>
                <td className="td text-xs text-slate-400">{r.open ? "running" : hold(r.ts, r.exitTs)}</td>
              </tr>
              <tr><td className="td pb-2 text-xs text-slate-500" colSpan={12}>
                <b className="text-slate-400">Why entered:</b> {(r.why || "-").replace(/\s*\[review:[^\]]+\]/g, "")}{r.exitWhy ? <> · <b className="text-slate-400">Why exited:</b> {r.exitWhy}</> : null}
                {reviewIdOf(r.why) && <button className="btn ml-2 text-xs" onClick={() => setOpenRv(openRv === r.key ? null : r.key)}>{openRv === r.key ? "hide hand review" : "show hand review (chart)"}</button>}
                {openRv === r.key && reviewIdOf(r.why) && <div className="mt-2 text-sm"><ReviewView id={reviewIdOf(r.why)!} /></div>}
              </td></tr>
            </React.Fragment>))}</tbody>
        </table></div>)}
      <div className="mt-2 text-[11px] text-slate-500">Open P&L = net if closed now (after charges). Option prices are model-estimated. Updates every few seconds.</div>
    </Card>
  );
}
