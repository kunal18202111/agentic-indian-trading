"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Stat, Table, inr, tone } from "@/components/ui";

export default function Options() {
  const r = useApi<any>("/api/options", 5000);
  const d = r.data, s = d?.stats;
  const upnl = (p: any) => (p.last_premium - p.entry_premium) * p.lot * p.lots - (p.entry_charges ?? 0);
  const openPnl = (d?.positions ?? []).reduce((a: number, p: any) => a + upnl(p), 0);
  return (
    <Page title="Index Options (PAPER, model-priced)" sub={d?.disclaimer ?? ""}>
      <Err error={r.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Stat label="Paper trades" value={s?.trades ?? 0} sub={`win rate ${s?.win_rate ?? 0}% · PF ${s?.profit_factor ?? "-"}`} />
        <Stat label="Net P&L (after charges)" value={inr(s?.net_pnl, 0)} cls={tone(s?.net_pnl)} />
        <Stat label="Open position P&L (model)" value={inr(openPnl, 0)} cls={tone(openPnl)} sub={`${(d?.positions ?? []).length} open · before exit charges`} />
        <Stat label="Today" value={inr(d?.day?.pnl, 0)} cls={tone(d?.day?.pnl)} sub={`${d?.day?.trades ?? 0}/${d?.config?.max_trades_per_day ?? "-"} trades`} />
        <Stat label="Mode" value={d?.mode ?? "-"} sub="runs only in PAPER, market hours" />
      </div>
      <Card title="What the system sees now (5m / 10m / 15m analysis, observed before any entry)">
        {Object.keys(d?.watch ?? {}).length === 0 && <div className="text-sm text-slate-500">Waiting for the first scan (every 5 minutes during market hours).</div>}
        {Object.entries(d?.watch ?? {}).map(([n, w]: any) => (
          <div key={n} className="mb-3 text-sm">
            <b>{n}</b> <Badge color={w.dir === "UP" ? "green" : w.dir === "DOWN" ? "red" : "amber"}>{w.dir ?? "no clear direction"}</Badge>
            <span className="ml-2 text-xs text-slate-500">observed {w.count} cycle(s) = {w.count * 5} min, needs {d?.config?.observe_cycles} cycles</span>
            <ul className="mt-1 text-slate-400">{(w.lines ?? []).map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
          </div>))}
      </Card>
      <Card title="Open option position (model premium)">
        <Table cols={["Index", "Contract", "Lots", "Entry", "Now (model)", "Stop", "Target", "P&L (after entry charges)", "Why entered"]}
          rows={(d?.positions ?? []).map((p: any) => [p.index, `${p.strike} ${p.kind} exp ${p.expiry}`, p.lots, p.entry_premium, p.last_premium, p.stop, p.target, <b key="u" className={tone(upnl(p))}>{inr(upnl(p), 0)}</b>, <span key="r" className="text-xs">{p.reason}</span>])}
          empty="No open option position" />
      </Card>
      <Card title="Closed option trades">
        <Table cols={["Exit time", "Contract", "Entry", "Exit", "Why exited", "Charges", "Net"]}
          rows={[...(d?.trades ?? [])].reverse().map((t: any) => [t.exit_ts?.slice(11, 19), `${t.index} ${t.strike} ${t.kind}`, t.entry_premium, t.exit_premium, t.exit_reason, inr(t.charges, 0),
            <span key="n" className={tone(t.net_pnl)}>{inr(t.net_pnl, 0)}</span>])} empty="No closed trades yet" />
      </Card>
      <Card title="Decision log">
        <ul className="text-xs text-slate-400">{(d?.log ?? []).map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
      </Card>
    </Page>
  );
}
