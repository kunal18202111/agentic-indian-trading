"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, inr, tone, useNow } from "@/components/ui";

const ist = (d: Date) => new Date(d.toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));
/** Where in the trading day we are, and what the engines are allowed to do in it. */
function phase(now: Date): { label: string; color: "slate" | "green" | "amber" | "blue" | "red"; next: string } {
  const t = ist(now), m = t.getHours() * 60 + t.getMinutes(), wk = t.getDay() === 0 || t.getDay() === 6;
  const hm = (x: number) => `${String(Math.floor(x / 60)).padStart(2, "0")}:${String(x % 60).padStart(2, "0")}`;
  const until = (x: number) => { const d = x - m; return d >= 60 ? `${Math.floor(d / 60)}h ${d % 60}m` : `${d}m`; };
  if (wk) return { label: "Weekend", color: "slate", next: "Markets reopen Monday 09:15" };
  if (m < 8 * 60 + 40) return { label: "Before autopilot start", color: "slate", next: `Autopilot starts 08:40 (in ${until(8 * 60 + 40)})` };
  if (m < 9 * 60 + 15) return { label: "Pre-open", color: "blue", next: `Market opens 09:15 (in ${until(9 * 60 + 15)})` };
  if (m < 9 * 60 + 45) return { label: "Observing the open", color: "amber", next: `Entries open 09:45 (in ${until(9 * 60 + 45)}); stock strategies can already signal` };
  if (m < 14 * 60) return { label: "Entries open", color: "green", next: `New option entries stop 14:00 (in ${until(14 * 60)})` };
  if (m < 15 * 60 + 10) return { label: "Managing exits only", color: "amber", next: `Square-off 15:10 (in ${until(15 * 60 + 10)})` };
  if (m < 15 * 60 + 30) return { label: "Square-off done, closing", color: "amber", next: "Market closes 15:30" };
  return { label: "Market closed", color: "slate", next: `Next session ${hm(9 * 60 + 15)}` };
}

/** One answer to "is it running, what is it doing, and why hasn't it traded?" for someone who is not watching the screen. */
export function AutopilotCard() {
  const now = useNow(15000);
  const h = useApi<any>("/api/health", 10000);
  const o = useApi<any>("/api/options", 10000);
  const hv = h.data, ov = o.data;
  const ph = phase(new Date(now));
  const watch = Object.entries(ov?.watch ?? {}) as [string, any][];
  const log: string[] = (ov?.log ?? []).slice(-8).reverse();
  const age = hv?.last_cycle_age_s;
  const problems: string[] = [];
  if (hv) {
    if (!hv.runner) problems.push("trading runner is stopped");
    if (hv.kill_switch) problems.push("kill switch is ON: no new entries");
    if (hv.simulated_data) problems.push("data feed is simulated");
    if (!hv.database) problems.push("database is down");
    if (hv.mode === "RESEARCH") problems.push("mode is RESEARCH: the system is not trading");
    if (age != null && age > 900 && hv.mode === "PAPER" && ph.color === "green") problems.push(`no decision cycle for ${Math.round(age / 60)} min`);
  }
  const today = ov?.day;
  return (
    <Card title="Autopilot now" right={<span className="text-xs text-slate-500">{ph.next}</span>}>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
        <Badge color={ph.color}>{ph.label}</Badge>
        <Badge color={hv?.mode === "PAPER" ? "blue" : "slate"}>{hv?.mode ?? "…"}</Badge>
        <Badge color={hv?.runner ? "green" : "red"}>{hv?.runner ? "runner on" : "runner off"}</Badge>
        <Badge color={hv?.kill_switch ? "red" : "green"}>{hv?.kill_switch ? "kill switch ON" : "kill switch off"}</Badge>
        <Badge color={hv?.manual_buys_locked ? "green" : "amber"}>{hv?.manual_buys_locked ? "manual buys locked (system decides)" : "manual buys allowed"}</Badge>
        <span className="text-slate-500">feed {hv?.data_source ?? "…"} · last cycle {age == null ? "none yet" : `${Math.round(age / 60)} min ago`}</span>
      </div>
      {problems.length > 0 && <div className="mb-3 rounded-md border border-amber-800 bg-amber-950/40 p-2 text-sm text-amber-200">Needs attention: {problems.join("; ")}.</div>}
      <div className="grid gap-4 md:grid-cols-2">
        <div>
          <div className="mb-1 text-xs uppercase tracking-wide text-slate-500">What the option engine sees</div>
          {watch.length ? watch.map(([name, w]) => (
            <div key={name} className="mb-2 rounded-md border border-line p-2 text-xs">
              <div className="mb-1 flex items-center gap-2"><b className="text-sm text-slate-200">{name}</b>
                <Badge color={w.dir === "UP" ? "green" : w.dir === "DOWN" ? "red" : "slate"}>{w.dir ?? "no direction"}</Badge>
                {w.dir && <span className="text-slate-500">held {w.count} cycle(s), needs 2</span>}</div>
              <ul className="space-y-0.5 text-slate-400">{(w.lines ?? []).slice(0, 4).map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
            </div>)) : <div className="text-xs text-slate-500">No scan yet. The engine looks at NIFTY and BANKNIFTY every 5 minutes during market hours.</div>}
          <div className="text-xs text-slate-400">Today: <b className="text-slate-200">{today?.trades ?? 0}</b> option trade(s), P&L <b className={tone(today?.pnl)}>{inr(today?.pnl ?? 0)}</b></div>
        </div>
        <div>
          <div className="mb-1 text-xs uppercase tracking-wide text-slate-500">Activity log (newest first)</div>
          {log.length ? <ul className="space-y-1 text-xs text-slate-300">{log.map((l, i) => <li key={i} className="border-l-2 border-slate-700 pl-2">{l}</li>)}</ul>
            : <div className="text-xs text-slate-500">Nothing yet today.</div>}
        </div>
      </div>
    </Card>
  );
}
