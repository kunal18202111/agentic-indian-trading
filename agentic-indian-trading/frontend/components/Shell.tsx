"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import React, { useEffect, useState } from "react";
import { LiveProvider, useLive } from "@/hooks/useLive";
import { registerPinAsker, send, setPin } from "@/services/api";
import { Badge, modeColor } from "./ui";
import { ChatDock } from "./ChatDock";

const NAV = [["/", "Overview"], ["/desk", "Trading Desk"], ["/market", "Live Market"], ["/research", "AI Research"], ["/ai", "AI Analyst & Paper Trial"], ["/radar", "Breakout Radar"], ["/rotation", "Rotation (monthly)"], ["/options", "Options (paper)"], ["/fno", "F&O chain & builder"], ["/signals", "Signals"],
  ["/positions", "Positions"], ["/orders", "Orders"], ["/history", "Trade History"], ["/strategies", "Strategies"],
  ["/agents", "Agents"], ["/risk", "Risk"], ["/broker", "Broker & Live Gate"], ["/settings", "Settings"]];

export function Shell({ children }: { children: React.ReactNode }) {
  return <LiveProvider><ShellInner>{children}</ShellInner></LiveProvider>;
}

function PinModal() {
  const [ask, setAsk] = useState<null | { why: string; done: (v: string | null) => void }>(null);
  const [val, setVal] = useState("");
  const [remember, setRemember] = useState(true);
  useEffect(() => { registerPinAsker((why) => new Promise((done) => { setVal(""); setAsk({ why, done }); })); return () => registerPinAsker(null); }, []);
  if (!ask) return null;
  const close = (v: string | null) => { if (v) setPin(v, remember); ask.done(v); setAsk(null); };
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60" role="dialog" aria-modal="true">
      <form className="card w-80 space-y-3" onSubmit={(e) => { e.preventDefault(); if (val) close(val); }}>
        <div className="text-sm font-semibold">Owner PIN</div>
        <div className="text-xs text-slate-400">{ask.why}</div>
        <input autoFocus type="password" className="input w-full" value={val} onChange={(e) => setVal(e.target.value)} placeholder="owner PIN" />
        <label className="flex items-center gap-2 text-xs text-slate-400"><input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />Remember on this device</label>
        <div className="flex justify-end gap-2"><button type="button" className="btn" onClick={() => close(null)}>Cancel</button><button className="btn" disabled={!val}>Continue</button></div>
      </form>
    </div>);
}

function ShellInner({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const { live, connected } = useLive();
  const [msg, setMsg] = useState("");
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  const age = live?.prices_at ? Math.max(0, Math.round((now - new Date(live.prices_at).getTime()) / 1000)) : null;
  const st = live?.status;
  // newest exchange trade time among indices/prices vs now = how far behind the exchange the screen is (free feeds are ~1-3 s)
  const ts = [...Object.values(live?.indices ?? {}), ...Object.values(live?.prices ?? {})].map((q: any) => Date.parse(q?.as_of ?? q?.ts ?? "")).filter((t) => t > 0);
  const lag = ts.length && connected ? Math.max(0, (now - Math.max(...ts)) / 1000) : null;
  const stop = async () => {
    if (!confirm("EMERGENCY STOP: block all new orders and cancel pending orders. Also close open positions?\n\nOK = stop AND flatten positions. Cancel = stop only.")) {
      try { setMsg(JSON.stringify(await send("/api/kill", "POST", { flatten: false }, false))); } catch (e: any) { setMsg(e.message); }
      return;
    }
    try { setMsg(JSON.stringify(await send("/api/kill", "POST", { flatten: true }, false))); } catch (e: any) { setMsg(e.message); }
  };
  return (
    <div className="flex min-h-screen">
      <aside className="w-52 shrink-0 border-r border-line bg-panel p-3">
        <div className="mb-4 px-2 text-sm font-bold tracking-wide text-slate-100">AGENTIC TRADING<div className="text-[10px] font-normal text-slate-500">NSE · intraday · personal use</div></div>
        <nav className="space-y-0.5">{NAV.map(([h, l]) => (
          <Link key={h} href={h} className={`block rounded-md px-2 py-1.5 text-sm ${path === h ? "bg-slate-700 text-white" : "text-slate-400 hover:bg-slate-800"}`}>{l}</Link>))}</nav>
      </aside>
      <main className="flex-1">
        <header className="sticky top-0 z-10 flex flex-wrap items-center gap-3 border-b border-line bg-bg/95 px-5 py-2 backdrop-blur">
          <Badge color={modeColor(st?.mode)}>{st?.mode ?? "…"}</Badge>
          {st?.kill_switch && <Badge color="red">KILL SWITCH ON</Badge>}
          {st?.halted && <Badge color="amber">HALTED</Badge>}
          <Badge color={st?.simulated_data ? "amber" : "slate"}>data: {st?.data_source ?? "?"}{st?.simulated_data ? " (SIMULATED)" : st?.data_source === "none" ? " (NO FEED: set LIVE_DATA_PROVIDER=yahoo in .env for free paper data)" : ""}</Badge>
          {live?.stream && <Badge color={live.stream.healthy ? "green" : live.stream.enabled ? "amber" : "slate"}>
            {live.stream.healthy ? `real-time stream · ${live.stream.subscribed} symbols` : live.stream.enabled ? `stream ${live.stream.connected ? "silent" : "reconnecting"}${live.stream.error ? ": " + String(live.stream.error).slice(0, 40) : ""}` : "stream off (REST polling)"}</Badge>}
          {age !== null && <Badge color={age > 60 ? "amber" : "slate"}>prices {age}s ago{age > 60 ? " (stale)" : ""}</Badge>}
          {lag !== null && <Badge color={lag > 5 ? "amber" : "green"}>tick lag {lag.toFixed(1)}s</Badge>}
          <span className={`text-xs ${connected ? "text-up" : "text-down"}`}>● {connected ? "live" : "disconnected"}</span>
          {st && <span className="ml-auto text-sm tabular-nums" title={st.pnl_note ?? ""}>
            Total P&L today <b className={(st.total_today_pnl ?? st.today_pnl) >= 0 ? "text-up" : "text-down"}>₹{Number(st.total_today_pnl ?? st.today_pnl).toLocaleString("en-IN", { maximumFractionDigits: 0 })}</b>
            <span className="ml-2 text-xs text-slate-500">equity {Number(st.today_pnl).toLocaleString("en-IN", { maximumFractionDigits: 0 })} · options {Number(st.options?.today ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 0 })}</span></span>}
          <button onClick={stop} className="btn-danger">EMERGENCY STOP</button>
        </header>
        {msg && <div className="border-b border-line bg-red-950/40 px-5 py-1 text-xs text-red-300">{msg}</div>}
        <div className="p-5">{children}</div>
        <PinModal />
        <ChatDock />
      </main>
    </div>
  );
}
