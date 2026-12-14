"use client";
import { useEffect, useMemo, useState } from "react";
import { ReadinessCard } from "@/components/Readiness";
import { useApi } from "@/hooks/useApi";
import { get, send } from "@/services/api";
import { Badge, Card, Err, Page, Stat, inr, tone } from "@/components/ui";

type Leg = { kind: string; side: string; strike: number; lots: number };
const fmt = (n: any, d = 2) => (n === null || n === undefined ? "-" : Number(n).toLocaleString("en-IN", { maximumFractionDigits: d }));
const PRESETS: [string, string][] = [["long_call", "Long call"], ["long_put", "Long put"], ["short_call", "Short call"], ["short_put", "Short put"], ["long_straddle", "Long straddle"], ["short_straddle", "Short straddle"],
  ["long_strangle", "Long strangle"], ["short_strangle", "Short strangle"], ["bull_call_spread", "Bull call spread"], ["bear_put_spread", "Bear put spread"], ["bull_put_spread", "Bull put spread (credit)"],
  ["bear_call_spread", "Bear call spread (credit)"], ["iron_condor", "Iron condor"], ["iron_butterfly", "Iron butterfly"], ["long_future", "Long future"], ["short_future", "Short future"], ["protective_put", "Future + put"]];

export default function FnO() {
  const [index, setIndex] = useState("NIFTY");
  const ch = useApi<any>(`/api/fno/chain?index=${index}&strikes=10`, 3000);
  const book = useApi<any>("/api/options", 5000);
  const [legs, setLegs] = useState<Leg[]>([]);
  const [label, setLabel] = useState("custom");
  const [an, setAn] = useState<any>(null);
  const [msg, setMsg] = useState("");
  const [force, setForce] = useState(false);
  const d = ch.data;

  useEffect(() => {
    if (!legs.length) { setAn(null); return; }
    const h = setTimeout(async () => {
      try { setAn(await send("/api/fno/strategy/analyze", "POST", { index, legs, label }, false)); } catch (e: any) { setAn({ ok: false, why: String(e?.message ?? e) }); }
    }, 300);
    return () => clearTimeout(h);
  }, [legs, index, label, d?.spot ? Math.round(d.spot / 5) : 0]);

  async function preset(name: string) {
    try {
      const all = await get(`/api/fno/presets?index=${index}&lots=1`);
      setLegs(all[name]); setLabel(name); setMsg("");
    } catch (e: any) { setMsg(String(e?.message ?? e)); }
  }
  const addLeg = (kind: string, side: string, strike: number) => { setLegs(l => [...l, { kind, side, strike, lots: 1 }]); setLabel("custom"); };
  async function place() {
    try {
      const r = await send("/api/fno/strategy/place", "POST", { index, legs, label, note: "F&O page", force });
      setMsg(`Placed (paper): ${label}, margin ${inr(r.package.margin, 0)}`); setLegs([]); book.reload?.();
    } catch (e: any) { setMsg(`Not placed: ${String(e?.message ?? e)}`); }
  }
  async function closePkg(id: string) {
    try { await send(`/api/fno/strategy/close/${id}`, "POST"); book.reload?.(); } catch (e: any) { setMsg(String(e?.message ?? e)); }
  }
  const a = an?.analysis;
  const sel = "rounded-md border border-line bg-bg px-2 py-1 text-sm";
  const iv = d?.iv_stats;

  return (
    <Page title="Futures & Options (PAPER, model-priced)" sub={d?.note ?? ""}>
      <Err error={ch.error} />
      <div className="flex items-center gap-3">
        <select className={sel} value={index} onChange={e => { setIndex(e.target.value); setLegs([]); }}><option>NIFTY</option><option>BANKNIFTY</option></select>
        <span className="text-sm text-slate-400">weekly/monthly expiry {d?.expiry} ({d?.days_to_expiry} days) · lot {d?.lot}</span>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Spot" value={fmt(d?.spot)} sub={`ATM ${fmt(d?.atm, 0)}`} />
        <Stat label="ATM straddle" value={fmt(d?.atm_straddle)} sub={`implied move ±${d?.implied_move_pct ?? "-"}%`} />
        <Stat label="India VIX / IV" value={`${d?.vix ?? "-"} / ${d?.iv_pct ?? "-"}%`} sub={iv?.available ? `IV percentile ${iv.percentile}% · rank ${iv.rank}%` : "IV history unavailable"} />
        <Stat label="Future fair value" value={fmt(d?.future?.fair_value)} sub={`basis ${fmt(d?.future?.basis)} (${d?.future?.basis_pct}%) · exp ${d?.future?.expiry}`} />
        <Stat label="Future margin (est.)" value={inr(d?.future?.margin_est, 0)} sub={`1 lot = ${d?.lot} qty`} />
        <Stat label="Margin in use" value={inr(book.data?.margin_used, 0)} sub={`budget ${inr((book.data?.config?.capital_rs ?? 0) * (book.data?.config?.max_margin_pct ?? 0) / 100, 0)}`} />
      </div>
      {iv?.available && <div className="text-xs text-slate-400">IV is {iv.view}. 1y VIX range {iv.low_1y}–{iv.high_1y}. {iv.caveat}</div>}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge color={d?.source === "upstox" ? "green" : "amber"}>{d?.source === "upstox" ? `REAL chain (Upstox) · ${d?.fetched_ago_s ?? "-"}s old` : "MODEL chain (Black-Scholes)"}</Badge>
        {d?.real_error && <span className="text-amber-300">{d.real_error}</span>}
        {(d?.unavailable ?? []).length > 0 && <span className="text-amber-300">Not available in model mode: {(d?.unavailable ?? []).join(", ")}. Put a free Upstox Analytics token in UPSTOX_ACCESS_TOKEN to get them.</span>}
      </div>
      {d?.oi_summary && <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="PCR (OI)" value={d.oi_summary.pcr ?? "-"} sub={d.oi_summary.pcr > 1.2 ? "put-heavy (often read as supportive)" : d.oi_summary.pcr < 0.8 ? "call-heavy (often read as bearish)" : "balanced"} />
        <Stat label="Max pain" value={fmt(d.oi_summary.max_pain, 0)} sub="expiry level least costly to option buyers" />
        <Stat label="Resistance (max call OI)" value={fmt(d.oi_summary.resistance, 0)} />
        <Stat label="Support (max put OI)" value={fmt(d.oi_summary.support, 0)} />
        <Stat label="Call OI change" value={fmt(d.oi_summary.ce_oi_change, 0)} cls={tone(-d.oi_summary.ce_oi_change)} sub="vs previous close" />
        <Stat label="Put OI change" value={fmt(d.oi_summary.pe_oi_change, 0)} cls={tone(d.oi_summary.pe_oi_change)} sub="vs previous close" />
      </div>}
      {d?.skew?.length > 0 && <div className="text-xs text-slate-400">IV skew (OTM side): {d.skew.map((s: any) => `${s.strike}:${s.iv_pct}%`).join("  ")}</div>}

      <Card title="Option chain. Click a CE/PE price to add a leg: left click = BUY, Alt+click = SELL">
        <div className="overflow-x-auto">
          <table className="w-full text-xs tabular-nums">
            <thead><tr className="text-slate-500">{d?.source === "upstox" && <><th>OI</th><th>ΔOI</th><th>Vol</th></>}<th>Δ</th><th>θ/day</th><th>IV%</th><th>CE bid</th><th>CE ask</th><th className="bg-slate-800 px-2">Strike</th><th>PE bid</th><th>PE ask</th><th>IV%</th><th>θ/day</th><th>Δ</th>{d?.source === "upstox" && <><th>Vol</th><th>ΔOI</th><th>OI</th></>}</tr></thead>
            <tbody>{(d?.rows ?? []).map((r: any) => (
              <tr key={r.strike} className={r.atm ? "border-y border-sky-700" : ""}>
                {d?.source === "upstox" && <><td className="text-slate-300">{fmt(r.ce.oi, 0)}</td><td className={tone(-(r.ce.oi_change ?? 0))}>{fmt(r.ce.oi_change, 0)}</td><td className="text-slate-500">{fmt(r.ce.volume, 0)}</td></>}
                <td className={r.ce.itm ? "bg-sky-950/40" : ""}>{r.ce.delta}</td><td className={r.ce.itm ? "bg-sky-950/40" : ""}>{r.ce.theta_day}</td><td className={r.ce.itm ? "bg-sky-950/40" : ""}>{r.ce.iv_pct}</td>
                <td className={`cursor-pointer hover:bg-slate-700 ${r.ce.itm ? "bg-sky-950/40" : ""}`} onClick={e => addLeg("CE", e.altKey ? "SELL" : "BUY", r.strike)}>{r.ce.bid}</td>
                <td className={`cursor-pointer hover:bg-slate-700 ${r.ce.itm ? "bg-sky-950/40" : ""}`} onClick={e => addLeg("CE", e.altKey ? "SELL" : "BUY", r.strike)}>{r.ce.ask}</td>
                <td className="bg-slate-800 px-2 text-center font-semibold">{r.strike}</td>
                <td className={`cursor-pointer hover:bg-slate-700 ${r.pe.itm ? "bg-sky-950/40" : ""}`} onClick={e => addLeg("PE", e.altKey ? "SELL" : "BUY", r.strike)}>{r.pe.bid}</td>
                <td className={`cursor-pointer hover:bg-slate-700 ${r.pe.itm ? "bg-sky-950/40" : ""}`} onClick={e => addLeg("PE", e.altKey ? "SELL" : "BUY", r.strike)}>{r.pe.ask}</td>
                <td className={r.pe.itm ? "bg-sky-950/40" : ""}>{r.pe.iv_pct}</td><td className={r.pe.itm ? "bg-sky-950/40" : ""}>{r.pe.theta_day}</td><td className={r.pe.itm ? "bg-sky-950/40" : ""}>{r.pe.delta}</td>
                {d?.source === "upstox" && <><td className="text-slate-500">{fmt(r.pe.volume, 0)}</td><td className={tone(r.pe.oi_change ?? 0)}>{fmt(r.pe.oi_change, 0)}</td><td className="text-slate-300">{fmt(r.pe.oi, 0)}</td></>}
              </tr>))}</tbody>
          </table>
        </div>
      </Card>

      <Card title="Strategy builder (payoff, break-even, odds, greeks, margin)">
        <div className="mb-2 flex flex-wrap gap-1">{PRESETS.map(([k, l]) => <button key={k} className={`btn ${label === k ? "bg-sky-800" : ""}`} onClick={() => preset(k)}>{l}</button>)}
          <button className="btn" onClick={() => { setLegs([]); setLabel("custom"); }}>Clear</button>
          <button className="btn" onClick={() => addLeg("FUT", "BUY", 0)}>+ Future</button></div>
        {legs.length === 0 && <div className="text-sm text-slate-500">Pick a preset or click prices in the chain to add legs.</div>}
        {legs.map((l, i) => (
          <div key={i} className="mb-1 flex flex-wrap items-center gap-2 text-sm">
            <button className={`btn ${l.side === "BUY" ? "text-green-400" : "text-red-400"}`} onClick={() => setLegs(legs.map((x, j) => j === i ? { ...x, side: x.side === "BUY" ? "SELL" : "BUY" } : x))}>{l.side}</button>
            <b>{l.kind === "FUT" ? "FUTURE" : `${l.strike} ${l.kind}`}</b>
            <label className="text-xs text-slate-400">lots <input type="number" min={1} max={4} className={`${sel} w-14`} value={l.lots} onChange={e => setLegs(legs.map((x, j) => j === i ? { ...x, lots: Math.max(1, Number(e.target.value) || 1) } : x))} /></label>
            {l.kind !== "FUT" && <><button className="btn" onClick={() => setLegs(legs.map((x, j) => j === i ? { ...x, strike: x.strike - (d?.step ?? 50) } : x))}>−</button><button className="btn" onClick={() => setLegs(legs.map((x, j) => j === i ? { ...x, strike: x.strike + (d?.step ?? 50) } : x))}>+</button></>}
            <span className="text-xs text-slate-400">{an?.legs?.[i] ? `fill ${an.legs[i].entry}` : ""}</span>
            <button className="text-slate-400 hover:text-white" onClick={() => setLegs(legs.filter((_, j) => j !== i))}>✕</button>
          </div>))}
        {an && !an.ok && <div className="mt-2 text-sm text-red-300">{an.why}</div>}
        {an?.readiness && <ReadinessCard rep={an.readiness} />}
        {an?.readiness && an.readiness.verdict !== "GO" && <label className="mt-1 flex items-center gap-2 text-xs text-amber-300"><input type="checkbox" checked={force} onChange={e => setForce(e.target.checked)} />Override the research verdict (owner decision, logged)</label>}
        {a && <div className="mt-3 space-y-3">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-6">
            <Stat label="Max profit" value={a.max_profit === null ? "unlimited" : inr(a.max_profit, 0)} cls="text-up" />
            <Stat label="Max loss" value={a.max_loss === null ? "unlimited*" : inr(-a.max_loss, 0)} cls="text-down" sub={`planned stop ${inr(an.stop_pnl, 0)} · target ${inr(an.target_pnl, 0)}`} />
            <Stat label="Model win chance" value={`${a.pop_pct}%`} sub={a.reward_risk ? `reward:risk ${a.reward_risk}` : ""} />
            <Stat label={a.net_credit ? "Net credit" : "Net debit"} value={inr(Math.abs(a.net_premium), 0)} />
            <Stat label="Margin needed (est.)" value={inr(a.margin, 0)} />
            <Stat label="Break-even(s)" value={a.breakevens.map((b: number) => fmt(b, 0)).join(" / ") || "-"} />
          </div>
          <div className={`rounded-md border p-2 text-sm ${a.entry_cost > 0.15 * Math.abs(an.stop_pnl) ? "border-amber-600 text-amber-300" : "border-line text-slate-300"}`}>
            <b>Cost to enter (spread + charges, both ways):</b> {inr(-a.entry_cost, 0)}{a.cost_points ? ` ≈ ${a.cost_points} index points` : ""} · the trade starts here.
            <b className="ml-2">Real stop room:</b> {inr(-a.stop_room, 0)}{a.stop_room_points ? ` ≈ ${a.stop_room_points} index points` : ""} before the {inr(an.stop_pnl, 0)} stop.
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs text-slate-300 md:grid-cols-4">
            <div>Delta <b>{fmt(a.greeks.delta, 1)}</b></div><div>Gamma <b>{fmt(a.greeks.gamma, 3)}</b></div>
            <div>Theta/day <b className={tone(a.greeks.theta_day)}>{inr(a.greeks.theta_day, 0)}</b></div><div>Vega/IV pt <b>{inr(a.greeks.vega_per_iv_pt, 0)}</b></div>
          </div>
          <Payoff a={a} />
          <ul className="list-disc pl-5 text-xs text-slate-400">{a.notes.map((n: string, i: number) => <li key={i}>{n}</li>)}</ul>
          <div className="flex items-center gap-3"><button className="btn bg-sky-700" onClick={place}>Place paper strategy</button><span className="text-xs text-slate-500">{a.model}. P&L before charges.</span></div>
        </div>}
        {msg && <div className="mt-2 text-sm text-amber-300">{msg}</div>}
      </Card>

      <Card title="Open strategies">
        {(book.data?.packages ?? []).length === 0 && <div className="text-sm text-slate-500">No open multi-leg strategy or future</div>}
        {(book.data?.packages ?? []).map((p: any) => (
          <div key={p.id} className="mb-2 rounded-md border border-line p-3 text-sm">
            <div className="flex flex-wrap items-center gap-2"><Badge color="amber">{p.label}</Badge><b>{p.index}</b><span className="text-slate-400">margin {inr(p.margin, 0)} · stop {inr(p.stop_pnl, 0)} · target {inr(p.target_pnl, 0)}</span>
              <span className="ml-auto text-base"><b className={tone(p.unrealised)}>{inr(p.unrealised, 0)}</b></span><button className="btn-danger" onClick={() => closePkg(p.id)}>Close now</button></div>
            <div className="mt-1 text-xs text-slate-400">{p.legs.map((l: any) => `${l.side} ${l.kind === "FUT" ? "FUT" : `${l.strike}${l.kind}`} x${l.lots} @ ${l.entry}`).join("  ·  ")}</div>
          </div>))}
      </Card>
    </Page>
  );
}

function Payoff({ a }: { a: any }) {
  const W = 720, H = 240, pad = 36;
  const { xs, expiry_pnl: e, now_pnl: n } = a;
  const all = [...e, ...n];
  const lo = Math.min(...all, 0), hi = Math.max(...all, 0);
  const span = hi - lo || 1;
  const X = (v: number) => pad + ((v - xs[0]) / (xs[xs.length - 1] - xs[0])) * (W - 2 * pad);
  const Y = (v: number) => H - pad - ((v - lo) / span) * (H - 2 * pad);
  const path = (ys: number[]) => ys.map((y, i) => `${i ? "L" : "M"}${X(xs[i]).toFixed(1)},${Y(y).toFixed(1)}`).join(" ");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full max-w-3xl rounded-md border border-line bg-bg" role="img" aria-label="payoff chart">
      <line x1={pad} x2={W - pad} y1={Y(0)} y2={Y(0)} stroke="#475569" strokeDasharray="4 3" />
      <line x1={X(a.spot)} x2={X(a.spot)} y1={pad / 2} y2={H - pad} stroke="#38bdf8" strokeDasharray="3 3" />
      <text x={X(a.spot) + 4} y={pad / 2 + 8} fill="#38bdf8" fontSize="10">spot {fmt(a.spot, 0)}</text>
      <path d={path(n)} fill="none" stroke="#a78bfa" strokeWidth="1.5" />
      <path d={path(e)} fill="none" stroke="#f59e0b" strokeWidth="2" />
      {a.breakevens.map((b: number, i: number) => <g key={i}><circle cx={X(b)} cy={Y(0)} r="3.5" fill="#f59e0b" /><text x={X(b)} y={Y(0) - 7} fill="#f59e0b" fontSize="10" textAnchor="middle">{fmt(b, 0)}</text></g>)}
      <text x={pad} y={12} fill="#94a3b8" fontSize="10">orange = at expiry · purple = today (T+0) · ₹{fmt(hi, 0)} max shown</text>
      <text x={pad} y={H - 8} fill="#94a3b8" fontSize="10">{fmt(xs[0], 0)}</text><text x={W - pad} y={H - 8} fill="#94a3b8" fontSize="10" textAnchor="end">{fmt(xs[xs.length - 1], 0)}</text>
      <text x={W - pad} y={Y(lo) - 3} fill="#94a3b8" fontSize="10" textAnchor="end">₹{fmt(lo, 0)}</text>
    </svg>
  );
}
