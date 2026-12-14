"use client";
import React from "react";

export const inr = (n: number | null | undefined, d = 0) =>
  n == null ? "-" : (n < 0 ? "-" : "") + "₹" + Math.abs(n).toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d });
export const pct = (n: number | null | undefined) => (n == null ? "-" : `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`);
export const tone = (n: number | null | undefined) => (n == null ? "" : n > 0 ? "text-up" : n < 0 ? "text-down" : "");

export function Card({ title, children, right }: { title?: string; children: React.ReactNode; right?: React.ReactNode }) {
  return (<div className="card">{(title || right) && <div className="mb-3 flex items-center justify-between">
    <h2 className="text-sm font-semibold text-slate-300">{title}</h2>{right}</div>}{children}</div>);
}
export function Stat({ label, value, sub, cls = "" }: { label: string; value: React.ReactNode; sub?: React.ReactNode; cls?: string }) {
  return (<div className="card"><div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
    <div className={`mt-1 text-2xl font-semibold tabular-nums ${cls}`}>{value}</div>{sub && <div className="mt-1 text-xs text-slate-500">{sub}</div>}</div>);
}
export function Badge({ children, color = "slate" }: { children: React.ReactNode; color?: "slate" | "green" | "red" | "amber" | "blue" }) {
  const c = { slate: "bg-slate-700 text-slate-200", green: "bg-green-900/60 text-green-300", red: "bg-red-900/60 text-red-300",
    amber: "bg-amber-900/60 text-amber-300", blue: "bg-blue-900/60 text-blue-300" }[color];
  return <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${c}`}>{children}</span>;
}
export function Table({ cols, rows, empty = "Nothing to show" }: { cols: string[]; rows: React.ReactNode[][]; empty?: React.ReactNode }) {
  if (!rows.length) return <div className="py-6 text-center text-sm text-slate-500">{empty}</div>;
  return (<div className="overflow-x-auto"><table className="w-full"><thead><tr className="border-b border-line">
    {cols.map((c) => <th key={c} className="th">{c}</th>)}</tr></thead><tbody>
    {rows.map((r, i) => <tr key={i} className="border-b border-line/50 hover:bg-slate-800/40">{r.map((c, j) => <td key={j} className="td">{c}</td>)}</tr>)}
  </tbody></table></div>);
}
/** Red when there is nothing to show; amber when older data is still on screen (`stale`), with how old it is. */
export function Err({ error, stale, updatedAt }: { error: string | null; stale?: boolean; updatedAt?: number | null }) {
  if (!error) return null;
  if (stale) {
    const mins = updatedAt ? Math.max(0, Math.round((Date.now() - updatedAt) / 60000)) : null;
    return <div className="mb-3 rounded-md border border-amber-800 bg-amber-950/40 p-2 text-sm text-amber-200">Showing last saved data{mins !== null ? ` (${mins} min old)` : ""}. Live refresh failed: {error}. Retrying automatically.</div>;
  }
  return <div className="mb-3 rounded-md border border-red-900 bg-red-950/50 p-2 text-sm text-red-300">API error: {error}</div>;
}
/** Server-side staleness (the backend answered, but from cached bars because the market-data feed was down). */
export function StaleNote({ stale, reason }: { stale?: boolean; reason?: string }) {
  return stale ? <div className="mb-3 rounded-md border border-amber-800 bg-amber-950/40 p-2 text-sm text-amber-200">Live market-data feed unavailable{reason ? ` (${reason})` : ""} - showing the last saved prices. This page refreshes itself when the feed recovers.</div> : null;
}
/** Where the numbers came from, when it is not the broker feed. */
export function SourceNote({ text }: { text?: string | null }) {
  return text ? <div className="mb-3 rounded-md border border-sky-900 bg-sky-950/40 p-2 text-sm text-sky-200">Data source: {text}</div> : null;
}
export function Skeleton({ rows = 3 }: { rows?: number }) {
  return <div className="space-y-2 animate-pulse">{Array.from({ length: rows }).map((_, i) => <div key={i} className="h-5 rounded bg-slate-800/70" />)}</div>;
}
export function Page({ title, children, sub }: { title: string; children: React.ReactNode; sub?: string }) {
  return (<div><h1 className="text-xl font-semibold">{title}</h1>{sub && <p className="mb-4 text-sm text-slate-500">{sub}</p>}
    <div className="mt-4 space-y-4">{children}</div></div>);
}
export const modeColor = (m: string) => (m === "LIVE_AUTONOMOUS" ? "red" : m === "LIVE_MONITORING" ? "amber" : m === "PAPER" ? "blue" : "slate") as any;

/** A number that flashes green/red for ~600 ms whenever it ticks up/down. */
export function Flash({ value, children, className = "" }: { value: number | null | undefined; children: React.ReactNode; className?: string }) {
  const prev = React.useRef<number | null | undefined>(value);
  const [dir, setDir] = React.useState<0 | 1 | -1>(0);
  const [n, setN] = React.useState(0);
  React.useEffect(() => {
    if (value == null || prev.current == null || value === prev.current) { prev.current = value; return; }
    setDir(value > prev.current ? 1 : -1); setN((k) => k + 1); prev.current = value;
    const t = setTimeout(() => setDir(0), 600);
    return () => clearTimeout(t);
  }, [value]);
  return <span key={dir ? n : "idle"} className={`${className} ${dir > 0 ? "flash-up" : dir < 0 ? "flash-down" : ""}`}>{children}</span>;
}
/** "3s", "2m", "1h" since an ISO time; amber when older than `warn` seconds. */
export function Age({ iso, now, warn = 30 }: { iso?: string | null; now: number; warn?: number }) {
  if (!iso) return <span className="text-slate-600">-</span>;
  const s = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  const t = s < 90 ? `${s}s` : s < 5400 ? `${Math.round(s / 60)}m` : `${Math.round(s / 3600)}h`;
  return <span className={s > warn ? "text-amber-400" : "text-slate-400"}>{t}</span>;
}
export function useNow(ms = 1000) {
  const [n, setN] = React.useState(Date.now());
  React.useEffect(() => { const t = setInterval(() => setN(Date.now()), ms); return () => clearInterval(t); }, [ms]);
  return n;
}

/** Format a timestamp in IST with the date. `naive` says how to read a string with no timezone: the orders table stores UTC,
 *  trade/position rows store IST. Never show a raw ISO slice: that mixed UTC and IST on different pages. */
export function fmtIST(ts?: string | null, naive: "utc" | "ist" = "ist", withDate = true): string {
  if (!ts) return "-";
  const has = /(Z|[+-]\d\d:?\d\d)$/.test(ts);
  const d = new Date(has ? ts : naive === "utc" ? ts + "Z" : ts + "+05:30");
  if (isNaN(d.getTime())) return ts;
  const o: Intl.DateTimeFormatOptions = { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false };
  const time = d.toLocaleTimeString("en-IN", o);
  return withDate ? `${d.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" })} ${time}` : time;
}
