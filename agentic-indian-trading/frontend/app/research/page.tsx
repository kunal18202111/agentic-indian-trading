"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Table } from "@/components/ui";
import { CandleChart } from "@/components/CandleChart";
import { TradeLedger } from "@/components/TradeLedger";
import { ReviewList } from "@/components/HandReview";

export default function Research() {
  const r = useApi("/api/research", 15000);
  const desk = useApi<any>("/api/desk", 30000);
  const sig = useApi("/api/signals?limit=20", 15000);
  const [sym, setSym] = useState<string>("");
  const noScan = !r.data?.as_of;                                                       // no decision cycle has run yet (before 09:15, evening, after a restart)
  const ideas: string[] = (desk.data?.stocks ?? []).map((x: any) => x.symbol).filter(Boolean);
  const cands: string[] = ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "NIFTYIT", "NIFTYAUTO", "NIFTYPHARMA", "NIFTYFMCG", "NIFTYMETAL", ...(r.data?.candidates?.length ? r.data.candidates : ideas)];
  const cur = sym || (r.data?.candidates?.[0] ?? ideas[0]) || "NIFTY";
  const [tf, setTf] = useState<string>("5m");
  const chart = useApi(`/api/candles/${cur}?interval=${tf}`, 20000);
  const isIdx = ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "NIFTYIT", "NIFTYAUTO", "NIFTYPHARMA", "NIFTYFMCG", "NIFTYMETAL"].includes(cur);
  const ix = useApi<any>(`/api/research/${isIdx ? cur : "NIFTY"}`, 15000);
  const tech = r.data?.technical?.[cur], news = r.data?.news?.[cur];
  const signalFor = (s: string) => (sig.data?.decisions ?? []).find((d: any) => d.symbol === s && d.action === "BUY");
  return (
    <Page title="AI Stock Research" sub={`Top candidates from the scanner · as of ${r.data?.as_of ?? "no cycle yet"} · data: ${r.data?.data_source ?? "?"}`}>
      <Err error={r.error} />
      {noScan && <div className="rounded-lg border border-amber-700/60 bg-amber-950/30 px-3 py-2 text-sm text-amber-200">
        The scanner has not run yet today: it runs every 5 minutes from 09:15 while the market is open, so technical analysis, news evidence and rejections fill in then.
        {ideas.length ? " Until then the buttons below are the trading desk's stock ideas from the last session, and the chart is live." : ""}</div>}
      <div className="flex flex-wrap gap-2">{cands.map((s: string) => (
        <button key={s} onClick={() => setSym(s)} className={`btn ${s === cur ? "bg-slate-700" : ""}`}>{s}{signalFor(s) ? " ●" : ""}</button>))}
        <input className="input w-28" placeholder="any symbol" onKeyDown={(e) => e.key === "Enter" && setSym((e.target as HTMLInputElement).value.toUpperCase())} /></div>
      <Card title={`${cur} · ${tf}`} right={<span className="flex items-center gap-2 text-xs text-slate-500">
        {["1m", "5m", "15m", "1h"].map((x) => <button key={x} onClick={() => setTf(x)} className={`btn ${x === tf ? "bg-slate-700" : ""}`}>{x}</button>)}
        <span>EMA9 blue · EMA20 amber · VWAP purple · Bollinger grey · S green / R red · {chart.data?.simulated ? "SIMULATED" : chart.data?.source}</span></span>}>
        {chart.error ? <div className="text-sm text-slate-500">{chart.error}</div> : chart.data && <CandleChart bars={chart.data.bars} levels={chart.data.levels} />}
      </Card>
      <TradeLedger symbol={cur} defaultAll title={`Your trades in ${cur}: entries, exits, profit / loss (all days)`} />
      {isIdx && ix.data?.deep?.tfs && <Card title={`${cur} technical analysis by timeframe · index ${ix.data.price ?? "-"} · VIX ${ix.data.iv?.vix ?? "-"} (${ix.data.iv?.view ?? "-"})`}>
        <Table cols={["Timeframe", "Trend", "Votes", "RSI", "ADX", "MACD hist", "Supertrend", "Close", "EMA20"]}
          rows={ix.data.deep.tfs.map((t: any) => [t.tf, <Badge key="s" color={String(t.state).includes("BULL") ? "green" : String(t.state).includes("BEAR") ? "red" : "amber"}>{t.state}</Badge>,
            `${t.net}/${t.of}`, t.rsi, t.adx, t.macd_hist, t.supertrend, t.close, t.ema20])} />
        <div className="mt-3 text-xs uppercase tracking-wide text-slate-500">Setups, checked against the same gates the engine uses</div>
        <ul className="mt-1 space-y-0.5 text-sm">{Object.entries(ix.data.stances ?? {}).map(([k, v]: any) => (
          <li key={k}><Badge color={v.verdict === "GO" ? "green" : v.verdict === "NO" ? "red" : "amber"}>{v.verdict}</Badge> {k}
            <span className="text-xs text-slate-500"> · {(v.checks ?? []).filter((c: any) => c.status === "FAIL").map((c: any) => c.check).join(", ") || "no failing checks"}</span></li>))}</ul>
      </Card>}
      <ReviewList name={cur} title={`Hand reviews of ${cur}: the chart read before any entry`} />
      <div className="grid gap-4 md:grid-cols-3">
        <Card title="Technical analysis">{tech ? <ul className="space-y-0.5 text-sm">
          <li>Trend <b>{tech.trend}</b> · Supertrend <b>{tech.supertrend}</b></li><li>RSI {tech.rsi} · ADX {tech.adx} · MACD hist {tech.macd_hist}</li>
          <li>VWAP {tech.vwap} · EMA9 {tech.ema9} · EMA20 {tech.ema20} · EMA50 {tech.ema50}</li><li>RVOL {tech.rvol ?? "-"} · momentum {tech.momentum_pct}% · BB position {tech.bb_pos}</li>
          <li>Support {tech.support?.join(", ") || "-"} · Resistance {tech.resistance?.join(", ") || "-"}</li>
          <li>Patterns {tech.patterns?.length ? tech.patterns.join(", ") : "none"} {tech.breakout && <Badge color="green">breakout</Badge>} {tech.breakdown && <Badge color="red">breakdown</Badge>}</li></ul>
          : <div className="text-sm text-slate-500">{isIdx ? "See the timeframe table above." : "Not a current candidate. Analysis exists only for scanner candidates."}</div>}</Card>
        <Card title="Strategy signal">{signalFor(cur) ? (() => { const d = signalFor(cur); return <ul className="space-y-0.5 text-sm">
          <li><Badge color="green">BUY</Badge> {d.strategy} · confidence {d.confidence}</li><li>Entry {d.entry_price} · Stop {d.stop_loss} · Target {d.target}</li>
          <li>Risk/reward {d.risk_reward} · qty {d.quantity}</li><li className="text-slate-400">{d.reasoning}</li>
          <li>Risk manager: {d.risk_approved ? <Badge color="green">approved</Badge> : <Badge color="red">rejected</Badge>} {(d.risk_reasons ?? []).join("; ")}</li>
          <li className="text-xs text-slate-500">signal {d.ts}</li></ul>; })() : <div className="text-sm text-slate-500">No active signal: NO TRADE is a valid outcome.</div>}</Card>
        <Card title="News evidence (timestamped)">{news ? <>
          <div className="mb-1 text-sm">Risk <Badge color={news.risk === "HIGH" ? "red" : news.risk === "LOW" ? "amber" : "green"}>{news.risk}</Badge> · sentiment {news.sentiment}</div>
          <ul className="space-y-1 text-xs">{(news.items ?? []).map((n: any, i: number) => (<li key={i}><Badge color={n.verified ? "blue" : "slate"}>{n.verified ? `tier ${n.tier}` : "unverified"}</Badge>{" "}
            <a className="underline" href={n.link} target="_blank" rel="noreferrer">{n.title}</a> <span className="text-slate-500">· {n.source} · {n.published}</span></li>))}</ul>
          {news.rumours_ignored > 0 && <div className="mt-1 text-xs text-amber-400">{news.rumours_ignored} unverified headline(s) flagged as rumour and ignored</div>}</> : <div className="text-sm text-slate-500">No news assessed for this symbol.</div>}</Card>
      </div>
      <Card title="Scanner rejections"><div className="max-h-40 overflow-auto text-xs text-slate-400">{Object.entries(r.data?.rejected ?? {}).map(([k, v]) => <div key={k}>{k}: {String(v)}</div>)}</div></Card>
    </Page>
  );
}
