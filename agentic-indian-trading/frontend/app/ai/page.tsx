"use client";
import { useState } from "react";
import { useApi } from "@/hooks/useApi";
import { send } from "@/services/api";
import { Badge, Card, Err, Page, Stat, Table, inr, tone } from "@/components/ui";

const verdictColor = (v: string) => (v === "APPROVE" ? "green" : v === "REDUCE" ? "amber" : v === "REJECT" ? "red" : "slate") as any;

export default function AiAnalyst() {
  const ai = useApi("/api/ai?limit=60", 8000);
  const pt = useApi("/api/paper-trial", 30000);
  const [msg, setMsg] = useState("");
  const [test, setTest] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const a = ai.data, t = pt.data, m = t?.metrics;

  const setMode = async (mode: string) => {
    try { await send("/api/config", "PUT", { llm_mode: mode }); setMsg(`AI mode set to ${mode}.`); ai.reload(); }
    catch (e: any) { setMsg("Rejected: " + e.message + " (enter the owner PIN on the Settings page first)"); }
  };
  const runTest = async () => {
    setBusy(true); setTest(null);
    try { setTest(await send("/api/ai/test", "POST")); } catch (e: any) { setMsg("Test failed: " + e.message); }
    setBusy(false);
  };

  return (
    <Page title="AI Analyst & Paper Trial"
      sub="A local open-source reasoning model reviews every trade the rules propose. It can only approve, shrink or block a trade - never create or enlarge one. The paper trial below tells you, with numbers, whether the system (and the AI) is ready for real money.">
      <Err error={ai.error || pt.error} />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Model" value={<span className="text-base">{a?.model ?? "-"}</span>} sub={`${a?.provider ?? "?"} · effort ${a?.reasoning_effort ?? "-"}`} />
        <Stat label="AI mode" value={<Badge color={a?.llm_mode === "gate" ? "red" : a?.llm_mode === "shadow" ? "blue" : "slate"}>{a?.llm_mode ?? "-"}</Badge>}
          sub={a?.llm_mode === "gate" ? `blocks below ${a?.min_confidence}% confidence; on failure: ${a?.fail_mode}` : a?.llm_mode === "shadow" ? "records verdicts, no effect on trades" : "not called"} />
        <Stat label="Reviews" value={a?.analyst?.calls ?? 0} sub={`${a?.analyst?.failures ?? 0} failed · avg ${a?.analyst?.avg_latency_ms ?? "-"} ms`} />
        <Stat label="Model status" value={<span className={a?.analyst?.last_error ? "text-down text-base" : "text-up text-base"}>{a?.analyst?.last_error ? "unreachable" : a?.analyst?.calls ? "answering" : "not used yet"}</span>}
          sub={a?.analyst?.last_error ?? a?.base_url} />
      </div>

      <Card title="Control" right={<span className="text-xs text-slate-400">{msg}</span>}>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-slate-400">AI mode:</span>
          {["off", "shadow", "gate"].map((x) => <button key={x} className={a?.llm_mode === x ? "btn" : "btn opacity-60"} onClick={() => setMode(x)}>{x}</button>)}
          <button className="btn ml-auto" disabled={busy} onClick={runTest}>{busy ? "Asking the model…" : "Test the model now"}</button>
        </div>
        <p className="mt-2 text-xs text-slate-500">Suggested: <b>shadow</b> for the first 10-15 paper days, then switch to <b>gate</b> only if the comparison below shows the trades the AI would have blocked were losers.</p>
        {test && <div className="mt-3 rounded-md border border-line p-3 text-sm">
          <div><Badge color={verdictColor(test.review.verdict)}>{test.review.verdict}</Badge> {test.review.ok ? `${test.review.confidence}% · ${test.review.latency_ms} ms` : `failed: ${test.review.error}`}</div>
          {test.review.ok && <div className="mt-1 text-slate-300">{test.review.summary}</div>}
          {test.review.reasons_against?.length > 0 && <div className="mt-1 text-xs text-slate-400">Against: {test.review.reasons_against.join(" · ")}</div>}
          {test.thinking_preview && <details className="mt-2 text-xs text-slate-500"><summary>Model's reasoning (preview)</summary><pre className="whitespace-pre-wrap">{test.thinking_preview}</pre></details>}
        </div>}
      </Card>

      <Card title={`Paper trial: ${t?.trading_days ?? 0} of ${t?.target_days ?? "-"} trading days · ${m?.trades ?? 0} of ${t?.target_trades ?? "-"} trades`}
        right={<Badge color={t?.ready_for_live_1_share ? "green" : "amber"}>{t?.ready_for_live_1_share ? "ready for live (1 share)" : "not ready"}</Badge>}>
        <div className="mb-3 h-2 w-full rounded bg-slate-800"><div className="h-2 rounded bg-blue-500" style={{ width: `${t?.progress_pct ?? 0}%` }} /></div>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
          <Stat label="Net P&L (after charges)" value={inr(m?.net_pnl, 0)} cls={tone(m?.net_pnl)} sub={`charges ${inr(m?.charges, 0)}`} />
          <Stat label="Win rate" value={m ? `${m.win_rate}%` : "-"} sub={`PF ${m?.profit_factor ?? "-"}`} />
          <Stat label="Expectancy / trade" value={inr(m?.expectancy, 2)} cls={tone(m?.expectancy)} />
          <Stat label="Max drawdown" value={inr(m?.max_drawdown, 0)} />
          <Stat label="Edge (R, 95% CI low)" value={t?.expectancy_ci ? t.expectancy_ci.lower_95 : "-"} cls={tone(t?.expectancy_ci?.lower_95)} sub={t?.expectancy_ci ? `mean ${t.expectancy_ci.mean_r}R` : "needs 5+ trades"} />
        </div>
        <ul className="mt-3 space-y-1 text-sm">{(t?.checks ?? []).map((c: any) => <li key={c.name}><span className={c.ok ? "text-up" : "text-down"}>{c.ok ? "✓" : "✗"}</span> {c.name} <span className="text-slate-500">· {c.detail}</span></li>)}</ul>
        <p className="mt-2 text-xs text-amber-300/80">{t?.honest_note}</p>
      </Card>

      <Card title="Is the AI adding value? (paper trades grouped by the AI's verdict)">
        <div className="mb-2 text-sm">{t?.ai?.verdict} · net with AI gate <b className={tone(t?.ai?.difference)}>{inr(t?.ai?.net_if_ai_gate_was_on, 0)}</b> vs all trades {inr(t?.ai?.net_all_trades, 0)} ({t?.ai?.trades_ai_would_block ?? 0} trades it would block)</div>
        <Table cols={["AI verdict", "Trades", "Net P&L", "Win rate", "Expectancy"]}
          rows={Object.entries(t?.ai?.by_verdict ?? {}).map(([k, v]: any) => [<Badge key="v" color={verdictColor(k)}>{k}</Badge>, v.trades,
            <span key="n" className={tone(v.net_pnl)}>{inr(v.net_pnl, 0)}</span>, `${v.win_rate}%`, inr(v.expectancy, 2)])} />
        <p className="mt-2 text-xs text-slate-500">{t?.ai?.note}</p>
      </Card>

      <Card title="Recent AI reviews">
        <Table cols={["Time", "Symbol", "Strategy", "Verdict", "Conf.", "Effect", "Summary / reasons against", "ms"]}
          rows={(a?.recent ?? []).map((r: any) => [r.ts.slice(5, 16).replace("T", " "), r.symbol, r.strategy,
            <Badge key="v" color={verdictColor(r.verdict)}>{r.ok ? r.verdict : "FAILED"}</Badge>, r.ok ? `${r.confidence}%` : "-", r.effect,
            <span key="s" className="text-xs">{r.ok ? `${r.review?.summary ?? ""}${r.review?.reasons_against?.length ? " · against: " + r.review.reasons_against.join("; ") : ""}` : r.review?.error}</span>, r.latency_ms])}
          empty="No reviews yet. Reviews happen when the rules propose a trade during market hours (09:30-14:30 IST)." />
      </Card>
    </Page>
  );
}
