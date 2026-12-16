"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { API } from "@/services/api";
import { Badge, Card, fmtIST } from "@/components/ui";

export const reviewIdOf = (text?: string | null) => /\[review:([^\]]+)\]/.exec(text ?? "")?.[1] ?? null;
const vcol = (v: string) => (v === "GO" ? "green" : v === "WAIT" ? "amber" : "red") as "green" | "amber" | "red";
const scol = (s: string) => (s === "PASS" ? "text-up" : s === "FAIL" ? "text-down" : s === "WARN" ? "text-amber-300" : "text-slate-500");

/** The drawn chart and the written reading for ONE review (id = "YYYY-MM-DD/HHMMSS-NAME-DIR"). */
export function ReviewView({ id }: { id: string }) {
  const r = useApi<any>(`/api/reviews/${id}`, 600000);
  const d = r.data;
  return (
    <div className="space-y-2">
      {d && <div className="text-sm"><Badge color={vcol(d.verdict)}>{d.verdict} {Math.round(d.score)}%</Badge> <span className="text-slate-300">{d.reading}</span></div>}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={`${API}/api/reviews/${id}/chart.svg`} alt="annotated chart" className="w-full rounded-md border border-line" />
      {d && <ul className="space-y-0.5 text-xs">{d.checks.map((c: any, i: number) => (
        <li key={i}><b className={scol(c.status)}>{c.status}</b> <b>{c.check}</b> <span className="text-slate-400">{c.why}</span></li>))}</ul>}
    </div>
  );
}

/** Recent hand reviews: what was read, whether it passed, and the chart behind it. `name` narrows to one instrument. */
export function ReviewList({ name, title }: { name?: string; title?: string }) {
  const r = useApi<any>("/api/reviews?limit=80", 10000);
  const [open, setOpen] = useState<string | null>(null);
  const rows = (r.data?.reviews ?? []).filter((x: any) => !name || x.name === name).slice(0, 25);
  return (
    <Card title={title ?? "Hand reviews: every entry is read off the chart first (indicators, structure, levels) and must pass"}>
      {rows.length === 0 && <div className="text-sm text-slate-500">No review yet today. A review is drawn each time the engine is about to enter a trade.</div>}
      <ul className="space-y-2">{rows.map((x: any) => (
        <li key={x.id} className="rounded-md border border-line p-2">
          <button className="flex w-full flex-wrap items-center gap-2 text-left text-sm" onClick={() => setOpen(open === x.id ? null : x.id)}>
            <Badge color={vcol(x.verdict)}>{x.verdict} {Math.round(x.score)}%</Badge>
            <b>{x.label}</b><span className="text-slate-400">{x.direction === "UP" ? "BUY side" : "SELL side"} @ {x.price}</span>
            <span className="text-xs text-slate-500">{fmtIST(x.at)}</span>
            <span className="ml-auto text-xs text-slate-500">{open === x.id ? "hide chart" : "show chart"}</span>
          </button>
          <div className="mt-1 text-xs text-slate-400">{x.headline}</div>
          {open === x.id && <div className="mt-2"><ReviewView id={x.id} /></div>}
        </li>))}</ul>
    </Card>
  );
}
