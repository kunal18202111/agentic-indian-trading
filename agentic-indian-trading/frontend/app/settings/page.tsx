"use client";
import { useEffect, useState } from "react";
import { useApi } from "@/hooks/useApi";
import { send, setPin, pin } from "@/services/api";
import { Card, Err, Page } from "@/components/ui";

const FIELDS: [string, string, string][] = [
  ["capital", "Capital (₹, max 1,00,000)", "number"], ["max_deployment_pct", "Max capital deployment %", "number"],
  ["risk_per_trade_pct", "Risk per trade %", "number"], ["daily_loss_pct", "Daily loss limit %", "number"],
  ["weekly_loss_pct", "Weekly loss limit %", "number"], ["max_drawdown_pct", "Max drawdown %", "number"],
  ["max_positions", "Max concurrent positions", "number"], ["min_risk_reward", "Min reward:risk (after costs)", "number"],
  ["max_sector_exposure_pct", "Max sector exposure %", "number"], ["min_avg_turnover_cr", "Min avg turnover (₹ crore)", "number"],
  ["max_spread_pct", "Max spread %", "number"], ["slippage_pct", "Slippage model %", "number"],
  ["first_entry_after", "First entry after (HH:MM)", "text"], ["no_new_entries_after", "No new entries after", "text"], ["square_off_time", "Square-off time (≤15:15)", "text"],
];
export default function Settings() {
  const c = useApi("/api/config", 0);
  const [form, setForm] = useState<any>({}); const [wl, setWl] = useState(""); const [p, setP] = useState(""); const [msg, setMsg] = useState("");
  useEffect(() => { if (c.data) { setForm(c.data); setWl(c.data.watchlist.join(", ")); } setP(pin()); }, [c.data]);
  const save = async () => {
    const changes: any = {}; FIELDS.forEach(([k, , t]) => { changes[k] = t === "number" ? Number(form[k]) : form[k]; });
    changes.watchlist = wl.split(",").map((s) => s.trim()).filter(Boolean);
    changes.strategies_enabled = form.strategies_enabled;
    try { await send("/api/config", "PUT", changes); setMsg("Saved."); c.reload(); } catch (e: any) { setMsg("Rejected: " + e.message); }
  };
  return (
    <Page title="System Settings" sub="The only place capital and risk numbers are edited. Values are validated server-side; leverage and overnight positions cannot be enabled.">
      <Err error={c.error} />
      <Card title="Owner PIN (remembered on this device; you are also asked automatically when an action needs it)"><div className="flex gap-2"><input type="password" className="input w-56" value={p} onChange={(e) => setP(e.target.value)} placeholder="OWNER_PIN from .env" />
        <button className="btn" onClick={() => { setPin(p, true); setMsg("PIN saved on this device."); }}>Use PIN</button></div></Card>
      <Card title="Capital & risk">
        <div className="grid gap-3 md:grid-cols-3">{FIELDS.map(([k, label, t]) => (<label key={k} className="text-xs text-slate-400">{label}
          <input className="input mt-1 w-full" type={t} step="any" value={form[k] ?? ""} onChange={(e) => setForm({ ...form, [k]: e.target.value })} /></label>))}</div>
        <div className="mt-3 flex flex-wrap gap-4 text-sm">{Object.keys(form.strategies_enabled ?? {}).map((s) => (<label key={s}><input type="checkbox" checked={form.strategies_enabled[s]}
          onChange={(e) => setForm({ ...form, strategies_enabled: { ...form.strategies_enabled, [s]: e.target.checked } })} /> {s}</label>))}</div>
        <label className="mt-3 block text-xs text-slate-400">Watchlist (comma-separated NSE symbols)<textarea className="input mt-1 w-full" rows={2} value={wl} onChange={(e) => setWl(e.target.value)} /></label>
        <div className="mt-3 flex items-center gap-3"><button className="btn" onClick={save}>Save settings</button><span className="text-sm text-slate-400">{msg}</span></div></Card>
    </Page>
  );
}
