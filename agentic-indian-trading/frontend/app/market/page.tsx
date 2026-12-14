"use client";
import { useApi } from "@/hooks/useApi";
import { useLive } from "@/hooks/useLive";
import { Age, Badge, Card, Err, Flash, Page, Table, pct, tone, useNow } from "@/components/ui";

export default function Market() {
  const m = useApi("/api/market", 5000);
  const now = useNow();
  const d = m.data;
  const { live, connected } = useLive();            // pushed every second over the WebSocket; the 2s poll is the fallback
  const merged = { ...(d?.indices ?? {}), ...(connected && live?.indices ? live.indices : {}) };
  const idx = Object.entries(merged) as [string, any][];
  return (
    <Page title="Live Market" sub={d ? `Source: ${live?.feed?.source ?? d.feed?.source ?? d.source}${d.simulated ? " (SIMULATED)" : ""}${live?.stream?.healthy ? " · push stream" : " · polling"} · day change is vs previous close · free feeds run ~1-3 s behind the exchange; BSE indices ~15 min` : ""}>
      <Err error={m.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {idx.map(([n, v]) => (<div key={n} className="card"><div className="flex items-center justify-between text-xs text-slate-500"><span>{n}</span>{v.available !== false && <Age iso={v.as_of} now={now} warn={n === "SENSEX" ? 1200 : 20} />}</div>
          {v.available === false ? <div className="text-sm text-slate-500">unavailable</div> : <>
            <div className="text-xl font-semibold tabular-nums"><Flash value={v.last}>{v.last?.toLocaleString("en-IN")}</Flash></div>
            <div className={`text-sm ${tone(v.change_pct)}`}>{pct(v.change_pct)}</div></>}</div>))}
      </div>
      <div className="grid gap-4 md:grid-cols-3">
        <Card title="Market regime"><div className="mb-2"><Badge color={d?.regime === "BULLISH" ? "green" : d?.regime === "BEARISH" ? "red" : "amber"}>{d?.regime ?? "n/a"}</Badge> <span className="text-xs text-slate-500">{d?.regime_live ? "live (every few seconds)" : "from last 5-min cycle"}</span></div>
          <ul className="text-sm text-slate-400">{(d?.notes ?? []).map((n: string, i: number) => <li key={i}>{n}</li>)}</ul></Card>
        <Card title="Market breadth (watchlist)"><div className="text-2xl tabular-nums"><span className="text-up">{d?.breadth?.advancing ?? 0}</span> / <span className="text-down">{d?.breadth?.declining ?? 0}</span></div>
          <div className="text-xs text-slate-500">advancing / declining of {d?.breadth?.universe ?? 0} scanned</div></Card>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Top gainers"><Table cols={["Symbol", "Price", "Change", "RVOL"]} rows={(d?.gainers ?? []).map((g: any) => [g.symbol, g.price, <span key="c" className="text-up">{pct(g.change_pct)}</span>, g.rvol ?? "-"])} empty="Waiting for live prices" /></Card>
        <Card title="Top losers"><Table cols={["Symbol", "Price", "Change", "RVOL"]} rows={(d?.losers ?? []).map((g: any) => [g.symbol, g.price, <span key="c" className="text-down">{pct(g.change_pct)}</span>, g.rvol ?? "-"])} empty="Waiting for live prices" /></Card>
      </div>
      <Card title={`Live watchlist (${Object.keys(live?.prices ?? {}).length} symbols)`} right={<span className="text-xs text-slate-500">updates on every tick</span>}>
        <Table cols={["Symbol", "Last", "Change", "Trade time", "Age", "Source"]}
          rows={Object.entries(live?.prices ?? {}).sort((a: any, b: any) => (b[1].chg ?? 0) - (a[1].chg ?? 0)).map(([sym, q]: any) => [
            <b key="s">{sym}</b>,
            <Flash key="p" value={q.ltp} className="tabular-nums">{q.ltp.toFixed(2)}</Flash>,
            <span key="c" className={tone(q.chg)}>{pct(q.chg)}</span>,
            new Date(q.ts).toLocaleTimeString("en-IN"), <Age key="a" iso={q.ts} now={now} warn={60} />, <span key="o" className="text-xs text-slate-500">{q.src ?? "-"}</span>])}
          empty="Prices appear during market hours (09:15-15:30 IST)" />
      </Card>
    </Page>
  );
}
