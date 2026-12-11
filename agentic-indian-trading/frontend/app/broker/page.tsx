"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { send } from "@/services/api";
import { Badge, Card, Err, Page } from "@/components/ui";

const MODES = ["RESEARCH", "PAPER", "LIVE_MONITORING", "LIVE_AUTONOMOUS"];
export default function Broker() {
  const b = useApi("/api/broker/status", 6000);
  const g = useApi("/api/live-gate", 8000);
  const c = useApi("/api/compliance", 15000);
  const m = useApi("/api/mode", 4000);
  const [msg, setMsg] = useState(""); const [note, setNote] = useState<Record<string, string>>({}); const [phrase, setPhrase] = useState("");
  const run = async (fn: () => Promise<any>) => { try { setMsg(JSON.stringify(await fn())); } catch (e: any) { setMsg("Refused: " + e.message); } b.reload(); g.reload(); c.reload(); m.reload(); };
  const login = async () => { try { const r = await (await fetch(process.env.NEXT_PUBLIC_API_URL + "/api/broker/zerodha/login-url")).json(); if (r.url) window.open(r.url, "_blank"); else setMsg(r.detail); } catch (e: any) { setMsg(e.message); } };
  return (
    <Page title="Broker & Live Gate" sub="Zerodha official login only. LIVE_AUTONOMOUS stays locked until every check below passes and you type the confirmation phrase.">
      <Err error={b.error} />
      {msg && <div className="rounded-md border border-line p-2 text-sm text-slate-300">{msg}</div>}
      <Card title="Zerodha Kite Connect" right={<button className="btn" onClick={login}>Log in to Zerodha</button>}>
        <div className="space-y-1 text-sm">
          <div>API credentials configured: {b.data?.configured ? <Badge color="green">yes</Badge> : <Badge color="red">no: set KITE_API_KEY / KITE_API_SECRET in .env</Badge>}</div>
          <div>Connected: {b.data?.connected ? <Badge color="green">yes</Badge> : <Badge>no</Badge>} · Token valid today: {String(b.data?.token_valid_today)} · WebSocket: {b.data?.websocket_healthy ? "healthy" : "not connected"}</div>
          <div className="text-xs text-slate-500">{b.data?.static_ip_note} Tokens expire daily (~06:00 IST): log in again each trading day.</div></div>
        <div className="mt-3 flex gap-2"><button className="btn" onClick={() => run(() => send("/api/broker/zerodha/reconnect", "POST"))}>Reconnect with today's token</button>
          <button className="btn" onClick={() => run(() => send("/api/broker/zerodha/disconnect", "POST"))}>Disconnect</button></div></Card>
      <Card title={`Trading mode: ${m.data?.mode ?? "…"}`}>
        <div className="flex flex-wrap gap-2">{MODES.filter((x) => x !== "LIVE_AUTONOMOUS").map((x) => <button key={x} className={`btn ${x === m.data?.mode ? "bg-slate-700" : ""}`}
          onClick={() => run(() => send("/api/mode", "POST", { mode: x }))}>{x}</button>)}</div>
        <div className="mt-3 flex flex-wrap items-center gap-2"><input className="input w-64" placeholder='type: ENABLE LIVE TRADING' value={phrase} onChange={(e) => setPhrase(e.target.value)} />
          <button className="btn-danger" disabled={!g.data?.can_enable_live} onClick={() => run(() => send("/api/mode", "POST", { mode: "LIVE_AUTONOMOUS", confirm: phrase }))}>Enable LIVE AUTONOMOUS (real money)</button></div>
        <p className="mt-1 text-xs text-slate-500">Upgrades need the owner PIN (Settings). Downgrades and the emergency stop never do. The system always boots into RESEARCH.</p></Card>
      <Card title={`Live gate: ${g.data?.can_enable_live ? "ALL CHECKS PASS" : "locked"}`}>
        <ul className="space-y-1 text-sm">{(g.data?.checks ?? []).map((k: any) => <li key={k.name}>{k.ok ? "✅" : "❌"} <b>{k.name}</b> <span className="text-slate-400">{k.detail}</span></li>)}</ul></Card>
      <Card title="Compliance attestations (owner-only facts the code cannot verify)">
        <ul className="space-y-3 text-sm">{Object.entries(c.data?.attestations ?? {}).map(([k, text]: any) => {
          const chk = (c.data?.checks ?? []).find((x: any) => x.name === k);
          return (<li key={k}><div>{chk?.ok ? "✅" : "❌"} <b>{k}</b> <span className="text-slate-400">{chk?.detail?.startsWith("attested") ? chk.detail : ""}</span></div>
            <div className="text-xs text-slate-400">{text}</div><div className="mt-1 flex gap-2">
              {k === "static_ip_registered" && <input className="input w-44" placeholder="registered static IP" value={note[k] ?? ""} onChange={(e) => setNote({ ...note, [k]: e.target.value })} />}
              <button className="btn" onClick={() => run(() => send("/api/compliance/attest", "POST", { name: k, note: note[k] ?? "" }))}>I confirm this</button>
              <button className="btn" onClick={() => run(() => send("/api/compliance/revoke", "POST", { name: k }))}>Revoke</button></div></li>); })}</ul>
        <p className="mt-3 text-xs text-amber-400">Review Zerodha's and the exchange's CURRENT retail-algo requirements yourself before attesting; this software cannot know them for you.</p></Card>
    </Page>
  );
}
