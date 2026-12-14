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
