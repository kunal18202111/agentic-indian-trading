"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Table } from "@/components/ui";

export default function Signals() {
  const s = useApi("/api/signals?limit=100", 10000);
  return (
    <Page title="Trading Signals" sub="Every strategy signal and every decision with its risk-manager outcome and reasoning.">
      <Err error={s.error} />
      <Card title="Decisions"><Table cols={["Time", "Symbol", "Action", "Strategy", "Entry", "Stop", "Target", "R:R", "Qty", "Conf.", "Risk", "Reasoning"]}
        rows={(s.data?.decisions ?? []).map((d: any) => [d.ts?.slice(11, 19), d.symbol, <Badge key="a" color={d.action === "BUY" ? "green" : "slate"}>{d.action}</Badge>,
          d.strategy, d.entry_price, d.stop_loss, d.target, d.risk_reward, d.quantity, d.confidence,
          d.risk_approved == null ? "-" : d.risk_approved ? <Badge key="r" color="green">ok</Badge> : <span key="r" title={(d.risk_reasons ?? []).join("; ")}><Badge color="red">rejected</Badge></span>,
          <span key="x" className="text-xs text-slate-400">{d.reasoning}</span>])} empty="No decisions yet" /></Card>
      <Card title="Raw strategy signals"><Table cols={["Time", "Bar", "Symbol", "Strategy", "Entry", "Stop", "Target", "Reasons"]}
        rows={(s.data?.signals ?? []).map((g: any) => [g.ts?.slice(11, 19), g.bar?.slice(11, 16), g.symbol, g.strategy, g.entry, g.stop, g.target, (g.reasons ?? []).join("; ")])} empty="No signals yet" /></Card>
    </Page>
  );
}
