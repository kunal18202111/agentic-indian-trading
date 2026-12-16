"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card } from "@/components/ui";

const ico: Record<string, string> = { PASS: "✓", WARN: "⚠", FAIL: "✗" };
const col: Record<string, string> = { PASS: "text-emerald-400", WARN: "text-amber-300", FAIL: "text-red-400" };
const vcol = (v: string) => (v === "GO" ? "green" : v === "WAIT" ? "amber" : "red");

/** The pre-trade research checklist. A NO or WAIT stops the paper trade unless the owner explicitly overrides. */
export function ReadinessCard({ rep, title = "Pre-trade research" }: { rep: any; title?: string }) {
  if (!rep) return null;
  return (
    <div className="mt-2 rounded-md border border-line p-2">
      <div className="mb-1 flex items-center gap-2 text-sm"><span className="font-medium">{title}</span><Badge color={vcol(rep.verdict) as any}>{rep.verdict}</Badge>
        <span className="text-xs text-slate-400">{rep.passes} pass · {rep.warns} warn · {rep.fails} fail</span></div>
      <ul className="space-y-0.5 text-xs">
        {rep.checks.map((c: any, i: number) => (
          <li key={i}><span className={`mr-1 ${col[c.status]}`}>{ico[c.status]}</span><span className="text-slate-300">{c.check}:</span> <span className="text-slate-400">{c.why}</span></li>))}
      </ul>
      <div className="mt-1 text-[11px] text-slate-500">{rep.disclaimer}</div>
    </div>
  );
}

const stc = (s: string) => (s === "BULL" ? "text-emerald-400" : s === "BEAR" ? "text-red-400" : "text-slate-400");

/** Full dossier for one index: timeframes, global cues, heavyweight news and a verdict per stance. */
export function ResearchPanel({ index }: { index: string }) {
  const r = useApi<any>(`/api/research/${index}`, 30000);
  const d = r.data;
  return (
    <Card title={`${index} research dossier${d ? ` · price ${d.price}` : ""}`}>
      {!d && <div className="text-xs text-slate-400">{r.error ?? "Gathering timeframes, global markets and news (first load can take ~10 s)..."}</div>}
      {d && <>
        <div className="mb-2 overflow-x-auto"><table className="w-full text-xs"><thead><tr className="text-left text-slate-400"><th>Timeframe</th><th>Read</th><th>Votes</th><th>RSI</th><th>ADX</th><th>Supertrend</th><th>MACD hist</th></tr></thead>
          <tbody>{d.deep.tfs.map((t: any) => (<tr key={t.tf}><td>{t.tf}</td><td className={stc(t.state)}>{t.state}</td><td>{t.net != null ? `${t.net > 0 ? "+" : ""}${t.net}/${t.of}` : "-"}</td><td>{t.rsi ?? "-"}</td><td>{t.adx ?? "-"}</td><td>{t.supertrend ?? "-"}</td><td>{t.macd_hist ?? "-"}</td></tr>))}</tbody></table></div>
        <div className="mb-2 text-xs text-slate-300"><b>Global:</b> {d.glob ? d.glob.summary : "unavailable"}
          {d.glob && <span className="text-slate-500"> · {d.glob.rows.filter((x: any) => x.chg_pct != null).map((x: any) => `${x.name} ${x.chg_pct >= 0 ? "+" : ""}${x.chg_pct}%`).join(" · ")}</span>}</div>
        <div className="mb-2 text-xs text-slate-300"><b>Heavyweights:</b> {d.news ? Object.entries(d.news).map(([s, v]: any) => `${s} ${v.risk}${v.sentiment ? ` (${v.sentiment > 0 ? "+" : ""}${v.sentiment})` : ""}`).join(" · ") : "unavailable"}</div>
        <div className="mb-1 text-xs text-slate-300"><b>Volatility:</b> {d.iv?.available ? `India VIX ${d.iv.vix}, ${d.iv.percentile}th percentile of the last year` : "unavailable"}</div>
        <div className="grid gap-2 md:grid-cols-3">{Object.entries(d.stances).map(([k, v]: any) => (
          <div key={k} className="rounded-md border border-line p-2"><div className="mb-1 text-xs">{k} <Badge color={vcol(v.verdict) as any}>{v.verdict}</Badge></div>
            <ul className="space-y-0.5 text-[11px]">{v.checks.filter((c: any) => c.status !== "PASS").map((c: any, i: number) => (<li key={i}><span className={col[c.status]}>{ico[c.status]}</span> {c.check}: <span className="text-slate-400">{c.why}</span></li>))}
              {v.checks.every((c: any) => c.status === "PASS") && <li className="text-emerald-400">all checks pass</li>}</ul></div>))}</div>
      </>}
    </Card>
  );
}

const acol = (a: string) => (a === "BUY" ? "green" : a === "SELL" ? "red" : a === "AVOID" ? "red" : a === "WATCH" ? "amber" : "slate");

/** The system's BUY / SELL / WAIT calls: index options and radar stocks, each with entry, invalidation, targets and reasons. */
export function Recommendations() {
  const r = useApi<any>("/api/recommendations", 30000);
  const d = r.data;
  return (
    <Card title="Recommendations: what the system would do now">
      {!d && <div className="text-xs text-slate-400">{r.error ?? "Working out the calls (first load can take ~10 s)..."}</div>}
      {d && <>
        <div className="grid gap-2 md:grid-cols-2">{d.index_calls.map((c: any) => (
          <div key={c.instrument} className="rounded-md border border-line p-2">
            <div className="mb-1 flex items-center gap-2 text-sm"><Badge color={acol(c.action) as any}>{c.action}</Badge><b>{c.instrument}</b><span className="text-xs text-slate-400">price {c.price} · confidence {c.confidence}</span></div>
            <div className="text-sm text-slate-100">{c.headline}</div>
            {c.action === "WAIT" ? <ul className="mt-1 space-y-0.5 text-xs text-slate-400">{(c.blockers ?? []).map((b: string, i: number) => <li key={i}>✗ {b}</li>)}</ul> : <>
              <div className="mt-1 text-xs text-slate-300">Entry {c.entry} · {c.invalidation} · targets {(c.targets ?? []).join(", ") || "-"} · {c.premium_stop}</div>
              {c.alternative && <div className="text-xs text-slate-400">{c.alternative}</div>}
              <ul className="mt-1 space-y-0.5 text-xs text-slate-400">{c.why.map((w: string, i: number) => <li key={i}>✓ {w}</li>)}{c.cautions.map((w: string, i: number) => <li key={`c${i}`} className="text-amber-300">⚠ {w}</li>)}</ul></>}
          </div>))}</div>
        {d.session && <div className="mt-2 text-xs text-amber-300">{d.session}</div>}
        {(() => { const rs = Array.from(new Set(d.stock_calls.map((s: any) => s.reason))); return rs.length === 1 && d.stock_calls.length > 1
          ? <div className="mt-2 rounded-md border border-amber-900/60 bg-amber-950/20 p-2 text-xs text-amber-200">Same status for every stock below: {String(rs[0])}</div> : null; })()}
        <div className="mt-2 text-xs text-slate-300"><b>Stocks:</b></div>
        <div className="overflow-x-auto"><table className="w-full text-xs [&_td]:py-1 [&_td]:pr-3 [&_th]:pb-1 [&_th]:pr-3"><thead><tr className="text-left text-slate-400"><th>Call</th><th>Symbol</th><th>Price</th><th>Entry</th><th>Stop</th><th>Target 1</th><th>Target 2</th><th>Setup</th><th>News</th>{new Set(d.stock_calls.map((s: any) => s.reason)).size > 1 && <th>Why</th>}</tr></thead>
          <tbody>{d.stock_calls.length ? d.stock_calls.map((s: any) => (<tr key={s.symbol}><td><Badge color={acol(s.action) as any}>{s.action}</Badge></td><td>{s.symbol}</td><td>{s.price}</td><td>{s.entry}</td><td>{s.stop}</td><td>{s.target_1}</td><td>{s.target_2}</td><td>{s.setup_score}</td><td>{s.news}</td>{new Set(d.stock_calls.map((x: any) => x.reason)).size > 1 && <td className="text-slate-400">{s.reason}</td>}</tr>)) : <tr><td colSpan={10} className="text-slate-400">No radar candidates yet (the radar scans during market hours).</td></tr>}</tbody></table></div>
        <div className="mt-2 text-[11px] text-slate-500">{d.global} {d.note}</div>
      </>}
    </Card>
  );
}
