"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Stat, Table, tone } from "@/components/ui";
import { Recommendations, ResearchPanel } from "@/components/Readiness";

const bcol = (b: string) => (b === "BULLISH" ? "green" : b === "BEARISH" ? "red" : "slate");

export default function Desk() {
  const r = useApi<any>("/api/desk", 15000);
  const d = r.data;
  const idx = d?.indices ?? {};
  const o = d?.options?.NIFTY;
  return (
    <Page title="Trading Desk" sub="Observes 09:15-09:45, locks a written plan, then only allows the engines to trade what the plan permits. It shows BUY / SELL / WAIT recommendations and places no orders itself. Option premiums are model prices.">
      <Err error={r.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Desk status" value={d?.status ?? "-"} sub={d?.locked_at ? `plan locked ${d.locked_at.slice(11, 16)}` : "plan locks at 09:45"} />
        <Stat label="Market bias" value={d?.market?.bias ?? "-"} cls={tone(d?.market?.score)} sub={d?.market ? `score ${d.market.score >= 0 ? "+" : ""}${d.market.score}` : ""} />
        <Stat label="India VIX" value={d?.market?.vix ?? "-"} sub={d?.market ? `${d.market.vix_change_pct >= 0 ? "+" : ""}${d.market.vix_change_pct}% today` : ""} />
        <Stat label="Entry gate" value={d?.gate_enabled ? "ON" : "OFF"} sub={d?.event_risk ? "EVENT RISK: no entries" : "no event risk"} />
      </div>
      <Recommendations />
      <ResearchPanel index="NIFTY" />
      <ResearchPanel index="BANKNIFTY" />
      <Card title="Desk note"><div className="text-sm text-slate-200">{d?.summary ?? "Loading..."}</div></Card>
      <div className="grid gap-3 md:grid-cols-2">
        {Object.values(idx).map((v: any) => (
          <Card key={v.name} title={`${v.name} ${v.price ?? ""}  `}>
            {v.error ? <div className="text-xs text-down">{v.error}</div> : <>
              <div className="mb-2"><Badge color={bcol(v.bias)}>{v.bias}</Badge> <span className="text-xs text-slate-400">score {v.score} · RSI {v.rsi} · gap {v.gap_pct}%</span></div>
              <div className="mb-2 text-xs text-slate-400">opening range {v.levels.or_low}-{v.levels.or_high}{v.levels.or_complete ? "" : " (forming)"} · VWAP {v.levels.vwap} · prev close {v.levels.prev_close} · pivot {v.levels.pivot} · R1 {v.levels.r1} · S1 {v.levels.s1} · EMA20d {v.levels.ema20_daily}</div>
              <ul className="space-y-0.5 text-xs text-slate-300">{v.reasons.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul>
            </>}
          </Card>
        ))}
      </div>
      {Object.values(d?.options ?? {}).map((p: any) => (
        <Card key={p.index} title={`${p.index} option plan (expiry ${p.expiry}, lot ${p.lot})${p.preferred ? ` · preferred: ${p.preferred === "CE" ? "CALL" : "PUT"}` : " · wait for the trigger"}`}>
          <Table cols={["Contract", "Premium (model)", "Lot cost", "Loss at stop", "Breakeven", "Fits risk limit"]}
            rows={Object.entries(p.contracts).map(([k, c]: any) => [`${c.strike} ${k}`, c.premium, `₹${c.lot_cost.toLocaleString("en-IN")}`, `₹${c.loss_at_stop.toLocaleString("en-IN")}`, c.breakeven, c.fits_risk_limit ? "yes" : "NO"])} empty="-" />
          <div className="mt-2 text-xs text-slate-300">CALL: {p.call_trigger.needs}. Trigger above {p.call_trigger.above}; targets {p.call_trigger.targets.join(", ") || "-"}; invalid below VWAP {p.call_trigger.invalid_below}.</div>
          <div className="text-xs text-slate-300">PUT: {p.put_trigger.needs}. Trigger below {p.put_trigger.below}; targets {p.put_trigger.targets.join(", ") || "-"}; invalid above VWAP {p.put_trigger.invalid_above}.</div>
          {p.note && <div className="mt-1 text-xs text-down">{p.note}</div>}
        </Card>
      ))}
      <Card title="Stock ideas (radar breakouts and breakdowns, after news and bias checks)">
        <Table cols={["Symbol", "Side", "Price", "Level", "Stop (risk)", "Checks", "News", "Verdict"]}
          rows={(d?.stocks ?? []).map((x: any) => [x.symbol, <Badge key="s" color={x.side === "BUY" ? "green" : "red"}>{x.side}</Badge>, x.price, x.level, `${x.stop} (${x.risk_pct}%)`, x.checks,
            <span key="n" className="text-xs">{x.news_risk}{x.headlines?.[0] ? `: ${x.headlines[0].slice(0, 70)}` : ""}</span>, <span key="v" className="text-xs">{x.verdict}</span>])} empty="No stock ideas yet" />
      </Card>
      <Card title="Market headlines (verified sources first)">
        <ul className="space-y-1 text-xs text-slate-300">{(d?.headlines ?? []).map((h: any, i: number) => (
          <li key={i}>{h.verified ? "✔" : "?"} {h.title} <span className="text-slate-500">[{h.source}{h.severe ? ", SEVERE" : ""}]</span></li>))}</ul>
      </Card>
    </Page>
  );
}
