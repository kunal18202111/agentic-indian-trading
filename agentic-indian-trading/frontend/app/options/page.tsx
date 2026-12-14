"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { get, send } from "@/services/api";
import { Badge, Card, Err, Page, Stat, Table, inr, tone } from "@/components/ui";

export default function Options() {
  const r = useApi<any>("/api/options", 5000);
  const d = r.data, s = d?.stats;
  const upnl = (p: any) => p.unrealised ?? ((p.last_premium - p.entry_premium) * p.lot * p.lots * (p.side === "SELL" ? -1 : 1) - (p.entry_charges ?? 0));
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
      <Ticket onDone={r.reload ?? (() => {})} />
      <Card title="What the system sees now (5m / 10m / 15m analysis, observed before any entry)">
        {Object.keys(d?.watch ?? {}).length === 0 && <div className="text-sm text-slate-500">Waiting for the first scan (every 5 minutes during market hours).</div>}
        {Object.entries(d?.watch ?? {}).map(([n, w]: any) => (
          <div key={n} className="mb-3 text-sm">
            <b>{n}</b> <Badge color={w.dir === "UP" ? "green" : w.dir === "DOWN" ? "red" : "amber"}>{w.dir ?? "no clear direction"}</Badge>
            <span className="ml-2 text-xs text-slate-500">observed {w.count} cycle(s) = {w.count * 5} min, needs {d?.config?.observe_cycles} cycles</span>
            <ul className="mt-1 text-slate-400">{(w.lines ?? []).map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
          </div>))}
      </Card>
      <Card title={`Open option positions (model premium) · margin in use ${inr(d?.margin_used, 0)}`}>
        {(d?.positions ?? []).length === 0 && <div className="text-sm text-slate-500">No open option position</div>}
        {(d?.positions ?? []).map((p: any, i: number) => <PositionCard key={i} p={p} pnl={upnl(p)} onDone={r.reload ?? (() => {})} />)}
      </Card>
      <Card title="Closed option trades">
        <Table cols={["Exit time", "Contract", "Entry", "Exit", "Why exited", "Charges", "Net"]}
          rows={[...(d?.trades ?? [])].reverse().map((t: any) => [t.exit_ts?.slice(11, 19), `${t.side ?? "BUY"} ${t.index} ${t.strike} ${t.kind} x${t.lots}`, t.entry_premium, t.exit_premium, t.exit_reason, inr(t.charges, 0),
            <span key="n" className={tone(t.net_pnl)}>{inr(t.net_pnl, 0)}</span>])} empty="No closed trades yet" />
      </Card>
      <Card title="Decision log">
        <ul className="text-xs text-slate-400">{(d?.log ?? []).map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
      </Card>
    </Page>
  );
}

const fmt = (n: any) => (n === null || n === undefined ? "-" : Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 }));

function AnalysisView({ a }: { a: any }) {
  if (!a) return null;
  const hrs = a.scenario_hours;
  return (
    <div className="space-y-2 text-sm">
      <div className="grid grid-cols-2 gap-2 md:grid-cols-6">
        <Stat label="Break-even" value={fmt(a.breakeven)} sub={`expected move ±${fmt(a.expected_move)} to expiry`} />
        <Stat label="Model win chance" value={`${a.pop_pct}%`} sub="risk-neutral, not a forecast" />
        <Stat label="Loss at stop" value={inr(-a.loss_at_stop, 0)} cls="text-down" sub={a.max_loss ? `max loss ${inr(-a.max_loss, 0)}` : "unlimited if stop is skipped"} />
        <Stat label="Gain at target" value={inr(a.gain_at_target, 0)} cls="text-up" sub={`reward:risk ${a.reward_risk ?? "-"}`} />
        <Stat label="Margin / premium" value={inr(a.margin, 0)} sub={`${a.days_to_expiry} days to expiry`} />
        <Stat label="Implied vol" value={`${a.iv_pct}%`} sub="India VIX x index factor" />
      </div>
      <div className="grid grid-cols-2 gap-2 text-xs text-slate-300 md:grid-cols-4">
        <div>Delta <b>{fmt(a.position.delta)}</b> (index points ≈ ₹ per point)</div>
        <div>Gamma <b>{fmt(a.position.gamma)}</b></div>
        <div>Theta/day <b className={a.position.theta_day >= 0 ? "text-up" : "text-down"}>{inr(a.position.theta_day, 0)}</b></div>
        <div>Vega per 1 IV pt <b>{inr(a.position.vega_per_iv_pt, 0)}</b></div>
      </div>
      <ul className="list-disc pl-5 text-xs text-slate-400">{a.notes.map((n: string, i: number) => <li key={i}>{n}</li>)}</ul>
      <div className="overflow-x-auto">
        <table className="w-full text-xs tabular-nums">
          <thead><tr className="text-left text-slate-500"><th className="py-1">Index move</th><th>Index</th><th>P&L now</th><th>After {hrs}h (decay)</th><th>IV −3 pts</th><th>IV +3 pts</th></tr></thead>
          <tbody>{a.scenarios.map((s: any, i: number) => (
            <tr key={i} className={s.move_pct === 0 ? "border-y border-line" : ""}>
              <td className="py-0.5">{s.move_pct > 0 ? "+" : ""}{s.move_pct}%</td><td>{fmt(s.spot)}</td>
              {["now", `after_${hrs}h`, "iv_down_3", "iv_up_3"].map(k => <td key={k} className={tone(s[k])}>{inr(s[k], 0)}</td>)}
            </tr>))}</tbody>
        </table>
      </div>
      <div className="text-[11px] text-slate-500">{a.model}. Scenario P&L is before charges.</div>
    </div>
  );
}

function PositionCard({ p, pnl, onDone }: { p: any; pnl: number; onDone: () => void }) {
  const [msg, setMsg] = useState("");
  const [open, setOpen] = useState(true);
  async function close() {
    try { await send(`/api/options/close/${p.index}`, "POST"); onDone(); } catch (e: any) { setMsg(String(e?.message ?? e)); }
  }
  return (
    <div className="mb-3 rounded-md border border-line p-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Badge color={p.side === "SELL" ? "red" : "green"}>{p.side === "SELL" ? "SHORT" : "LONG"}</Badge>
        <b>{p.index} {p.strike} {p.kind}</b><span className="text-slate-400">x{p.lots} lot ({p.lot * p.lots} qty) · exp {p.expiry} · spot {fmt(p.spot)}</span>
        <span className="ml-auto text-base"><b className={tone(pnl)}>{inr(pnl, 0)}</b></span>
        <button className="btn" onClick={() => setOpen(!open)}>{open ? "hide analysis" : "analysis"}</button>
        <button className="btn-danger" onClick={close}>Close now</button>
      </div>
      <div className="mt-1 text-xs text-slate-400">entry {p.entry_premium} · now {p.last_premium} (exit price {p.exit_price}) · stop {p.stop} · target {p.target} · margin {inr(p.margin, 0)}</div>
      <div className="mt-1 text-xs text-slate-500">{p.reason}</div>
      {msg && <div className="text-xs text-red-300">{msg}</div>}
      {open && <div className="mt-2 border-t border-line pt-2"><AnalysisView a={p.live_analysis} /></div>}
    </div>
  );
}

function Ticket({ onDone }: { onDone: () => void }) {
  const [f, setF] = useState({ index: "NIFTY", kind: "CE", side: "BUY", strike: "", lots: "" });
  const [res, setRes] = useState<any>(null);
  const [msg, setMsg] = useState("");
  const q = () => `index=${f.index}&kind=${f.kind}&side=${f.side}` + (f.strike ? `&strike=${f.strike}` : "") + (f.lots ? `&lots=${f.lots}` : "");
  async function analyze() {
    setMsg(""); setRes(null);
    try { setRes(await get(`/api/options/analyze?${q()}`)); } catch (e: any) { setMsg(String(e?.message ?? e)); }
  }
  async function place() {
    setMsg("");
    try {
      const r = await send("/api/options/manual", "POST", { index: f.index, kind: f.kind, side: f.side, strike: f.strike ? Number(f.strike) : null, lots: f.lots ? Number(f.lots) : null, note: "dashboard ticket" });
      setMsg(`Placed (paper): ${f.side} ${f.index} ${r.position.strike} ${f.kind} x${r.position.lots} @ ${r.position.entry_premium}`); setRes(null); onDone();
    } catch (e: any) { setMsg(`Not placed: ${String(e?.message ?? e)}`); }
  }
  const sel = "rounded-md border border-line bg-bg px-2 py-1 text-sm";
  return (
    <Card title="Trade ticket: analyze first, then place (paper). Buy or sell, call or put">
      <div className="flex flex-wrap items-end gap-2 text-sm">
        <label>Index<select className={`${sel} block`} value={f.index} onChange={e => setF({ ...f, index: e.target.value })}><option>NIFTY</option><option>BANKNIFTY</option></select></label>
        <label>Type<select className={`${sel} block`} value={f.kind} onChange={e => setF({ ...f, kind: e.target.value })}><option value="CE">CALL (CE)</option><option value="PE">PUT (PE)</option></select></label>
        <label>Side<select className={`${sel} block`} value={f.side} onChange={e => setF({ ...f, side: e.target.value })}><option value="BUY">BUY (long)</option><option value="SELL">SELL (write)</option></select></label>
        <label>Strike<input className={`${sel} block w-24`} placeholder="ATM" value={f.strike} onChange={e => setF({ ...f, strike: e.target.value })} /></label>
        <label>Lots<input className={`${sel} block w-16`} placeholder="auto" value={f.lots} onChange={e => setF({ ...f, lots: e.target.value })} /></label>
        <button className="btn" onClick={analyze}>Analyze</button>
        <button className="btn bg-sky-700" onClick={place}>Place paper trade</button>
      </div>
      <div className="mt-1 text-[11px] text-slate-500">Lots left blank = sized so the loss at the stop stays within the per-trade limit. Selling has unlimited theoretical risk and blocks margin.</div>
      {msg && <div className="mt-2 text-sm text-amber-300">{msg}</div>}
      {res && !res.ok && <div className="mt-2 text-sm text-red-300">Cannot place: {res.why}</div>}
      {res?.contract && <div className="mt-2 text-xs text-slate-300">{res.contract.side} {res.contract.index} {res.contract.strike} {res.contract.kind} x{res.contract.lots} · exp {res.contract.expiry} · fill {res.contract.entry_premium} · stop {res.contract.stop} · target {res.contract.target}</div>}
      {res?.analysis && <div className="mt-2"><AnalysisView a={res.analysis} /></div>}
    </Card>
  );
}
