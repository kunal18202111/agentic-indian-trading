"use client";
import { useApi } from "@/hooks/useApi";
import { useLive } from "@/hooks/useLive";
import { Badge, Card, Err, Page, Table, pct, tone } from "@/components/ui";

export default function Market() {
  const m = useApi("/api/market", 2000);
  const d = m.data;
  const { live, connected } = useLive();            // pushed every second over the WebSocket; the 2s poll is the fallback
  const merged = { ...(d?.indices ?? {}), ...(connected && live?.indices ? live.indices : {}) };
  const idx = Object.entries(merged) as [string, any][];
  return (
    <Page title="Live Market" sub={d ? `Source: ${d.feed?.ok ? (d.feed.source === "angel-live" ? "Angel One live" : "Groww live") : d.source}${d.simulated ? " (SIMULATED)" : d.feed?.ok ? " (exchange feed, day change vs previous close)" : d.source === "none" ? " (NO LIVE FEED: set ANGEL_* in .env)" : ""}${d.feed?.age_s != null ? ` · updated ${d.feed.age_s}s ago` : ""}${!d.feed?.ok && d.feed?.error ? ` · Live feed off: ${d.feed.error}` : ""} · day change is vs previous close` : ""}>
      <Err error={m.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {idx.map(([n, v]) => (<div key={n} className="card"><div className="text-xs text-slate-500">{n}</div>
          {v.available === false ? <div className="text-sm text-slate-500">unavailable</div> : <>
            <div className="text-xl font-semibold tabular-nums">{v.last?.toLocaleString("en-IN")}</div>
            <div className={`text-sm ${tone(v.change_pct)}`}>{pct(v.change_pct)}</div></>}</div>))}
      </div>
      <div className="grid gap-4 md:grid-cols-3">
        <Card title="Market regime"><div className="mb-2"><Badge color={d?.regime === "BULLISH" ? "green" : d?.regime === "BEARISH" ? "red" : "amber"}>{d?.regime ?? "n/a"}</Badge> <span className="text-xs text-slate-500">{d?.regime_live ? "live (every few seconds)" : "from last 5-min cycle"}</span></div>
          <ul className="text-sm text-slate-400">{(d?.notes ?? []).map((n: string, i: number) => <li key={i}>{n}</li>)}</ul></Card>
        <Card title="Market breadth (watchlist)"><div className="text-2xl tabular-nums"><span className="text-up">{d?.breadth?.advancing ?? 0}</span> / <span className="text-down">{d?.breadth?.declining ?? 0}</span></div>
          <div className="text-xs text-slate-500">advancing / declining of {d?.breadth?.universe ?? 0} scanned</div></Card>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Top gainers"><Table cols={["Symbol", "Price", "Change", "RVOL"]} rows={(d?.gainers ?? []).map((g: any) => [g.symbol, g.price, <span key="c" className="text-up">{pct(g.change_pct)}</span>, g.rvol ?? "-"])} empty="Run a scan first" /></Card>
        <Card title="Top losers"><Table cols={["Symbol", "Price", "Change", "RVOL"]} rows={(d?.losers ?? []).map((g: any) => [g.symbol, g.price, <span key="c" className="text-down">{pct(g.change_pct)}</span>, g.rvol ?? "-"])} empty="Run a scan first" /></Card>
      </div>
    </Page>
  );
}
