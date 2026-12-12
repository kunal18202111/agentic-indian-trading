"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Skeleton, SourceNote, Stat, StaleNote, Table, inr, pct, tone } from "@/components/ui";

export default function Rotation() {
  const r = useApi<any>("/api/rotation", 60000);
  const d = r.data, f = d?.filter, p = d?.portfolio;
  const held = new Set((p?.holdings ?? []).map((h: any) => h.symbol));
  return (
    <Page title="Monthly Momentum Rotation" sub="Research shortlist and a VIRTUAL paper portfolio. No orders are placed. Not advice; the backtested edge over NIFTY is small (mainly a smaller drawdown).">
      <Err error={r.error} stale={r.stale} updatedAt={r.updatedAt} />
      <SourceNote text={d?.data_source_note} />
      <StaleNote stale={d?.stale} reason={d?.stale_reason ?? (d?.stale_symbols ? `${Object.keys(d.stale_symbols).length} symbols from cache` : undefined)} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Market filter" value={f ? (f.on ? "ON (invest)" : "OFF (cash)") : "-"} cls={f?.on ? "text-up" : "text-down"} sub={f ? `NIFTY ${f.nifty.toLocaleString("en-IN")} vs 200d EMA ${f.ema200.toLocaleString("en-IN")}` : ""} />
        <Stat label="Paper portfolio" value={inr(p?.equity, 0)} sub={`started ${p?.start ?? "-"} with ${inr(p?.start_equity, 0)}`} />
        <Stat label="Portfolio return" value={p ? pct(p.return_pct) : "-"} cls={tone(p?.return_pct)} />
        <Stat label="NIFTY over same period" value={p ? pct(p.nifty_return_pct) : "-"} cls={tone(p?.nifty_return_pct)} sub="beating NIFTY is the real test" />
      </div>
      <Card title={`Top 10 by 12-1 month momentum (as of ${d?.as_of ?? "-"} close)`}>
        <Table cols={["#", "Symbol", "12-1m", "6-1m", "Last", "In paper portfolio"]}
          rows={(r.loading && !d ? [] : d?.picks ?? []).map((x: any, i: number) => [i + 1, x.symbol, <span key="a" className={tone(x.mom_12_1)}>{pct(x.mom_12_1)}</span>,
            <span key="b" className={tone(x.mom_6_1)}>{pct(x.mom_6_1)}</span>, x.price.toLocaleString("en-IN"), held.has(x.symbol) ? <Badge key="h" color="green">held</Badge> : "-"])} empty={r.loading ? <Skeleton rows={4} /> : "No ranked picks yet"} />
      </Card>
      <Card title="Paper holdings (equal weight, rebalanced on the first refresh of each month)">
        <Table cols={["Symbol", "Qty", "Entry", "Price", "P&L", "Value"]}
          rows={(p?.holdings ?? []).map((h: any) => [h.symbol, h.qty, h.entry.toLocaleString("en-IN"), h.price.toLocaleString("en-IN"),
            <span key="p" className={tone(h.pnl_pct)}>{pct(h.pnl_pct)}</span>, inr(h.value, 0)])} empty="All cash (market filter is OFF)" />
        <div className="mt-2 text-xs text-slate-500">cash {inr(p?.cash, 0)} · last rebalance {p?.last_rebalance ?? "-"}</div>
      </Card>
      <Card title="Rebalance history">
        <Table cols={["Date", "Why", "Equity", "Cost", "Holdings"]} rows={(p?.history ?? []).map((h: any) => [h.date, h.reason, inr(h.equity, 0), inr(h.cost, 0), h.holdings.join(", ") || "cash"])} empty="-" />
      </Card>
      <div className="text-xs text-slate-500">{d?.note}</div>
    </Page>
  );
}
