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
export function Table({ cols, rows, empty = "Nothing to show" }: { cols: string[]; rows: React.ReactNode[][]; empty?: string }) {
  if (!rows.length) return <div className="py-6 text-center text-sm text-slate-500">{empty}</div>;
  return (<div className="overflow-x-auto"><table className="w-full"><thead><tr className="border-b border-line">
    {cols.map((c) => <th key={c} className="th">{c}</th>)}</tr></thead><tbody>
    {rows.map((r, i) => <tr key={i} className="border-b border-line/50 hover:bg-slate-800/40">{r.map((c, j) => <td key={j} className="td">{c}</td>)}</tr>)}
  </tbody></table></div>);
}
export function Err({ error }: { error: string | null }) {
  return error ? <div className="mb-3 rounded-md border border-red-900 bg-red-950/50 p-2 text-sm text-red-300">API error: {error}</div> : null;
}
export function Page({ title, children, sub }: { title: string; children: React.ReactNode; sub?: string }) {
  return (<div><h1 className="text-xl font-semibold">{title}</h1>{sub && <p className="mb-4 text-sm text-slate-500">{sub}</p>}
    <div className="mt-4 space-y-4">{children}</div></div>);
}
export const modeColor = (m: string) => (m === "LIVE_AUTONOMOUS" ? "red" : m === "LIVE_MONITORING" ? "amber" : m === "PAPER" ? "blue" : "slate") as any;
