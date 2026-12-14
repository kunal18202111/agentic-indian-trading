"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Table, fmtIST } from "@/components/ui";

export default function Agents() {
  const a = useApi("/api/agents", 4000);
  const au = useApi("/api/audit?limit=40", 10000);
  return (
    <Page title="Agent Monitoring" sub="Ten agents orchestrated by LangGraph. Agents analyse and propose; only the deterministic risk engine and execution gates can place orders.">
      <Err error={a.error} />
      <div className="grid gap-3 md:grid-cols-2">{(a.data?.agents ?? []).map((g: any) => (
        <Card key={g.name} title={g.name} right={<Badge color={g.status === "OK" ? "green" : g.status === "ERROR" ? "red" : g.status === "RUNNING" ? "blue" : "slate"}>{g.status}</Badge>}>
          <div className="text-xs text-slate-500">task: {g.task || "-"} · last run {g.last_run ?? "never"}</div>
          {g.last_error && <div className="mt-1 text-xs text-red-400">{g.last_error}</div>}
          <ul className="mt-2 space-y-0.5 text-xs text-slate-400">{g.history.slice(0, 3).map((h: any, i: number) => <li key={i}>{fmtIST(h.ts, "utc", false)} · {h.summary || h.error} · {h.ms}ms</li>)}</ul></Card>))}</div>
      <Card title="Decision / event history"><Table cols={["Time", "Agent", "Status", "Summary", "ms"]}
        rows={(a.data?.events ?? []).slice(0, 60).map((e: any) => [fmtIST(e.ts, "utc", false), e.agent, e.status, <span key="s" className="text-xs">{e.summary}{e.error ? ` · ${e.error}` : ""}</span>, e.ms])} /></Card>
      <Card title={`Audit trail (hash chain ${au.data?.intact ? "intact" : "BROKEN"})`}><div className="max-h-64 overflow-auto text-xs text-slate-400">
        {(au.data?.entries ?? []).map((e: any, i: number) => <div key={i}>{fmtIST(e.ts, "utc", false)} [{e.actor}] <b>{e.event}</b> {JSON.stringify(e.payload).slice(0, 140)}</div>)}</div></Card>
    </Page>
  );
}
