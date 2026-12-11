"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Stat, Table, pct, tone } from "@/components/ui";

const row = (x: any, side: string) => [x.symbol, <Badge key="s" color={side === "UP" ? "green" : "red"}>{side}</Badge>, x.price.toLocaleString("en-IN"),
  <span key="c" className={tone(x.chg_pct)}>{pct(x.chg_pct)}</span>, x.rvol, `${x.score}/6`, x.breakout_level.toLocaleString("en-IN"),
  `${x.stop.toLocaleString("en-IN")} (${x.risk_pct}%)`, <span key="p" className="text-xs text-slate-400">{x.passed.join(", ")}</span>];
const cols = ["Symbol", "Side", "Price", "Day", "Rvol", "Checks", "Breakout level", "Stop (risk)", "Passed"];

export default function Radar() {
  const r = useApi<any>("/api/radar", 30000);
  const d = r.data;
  return (
    <Page title="Breakout Radar" sub="Wide-universe scan on 5-minute charts, refreshed every 2 minutes. Up-breakouts feed the trading scan (where all pre-trade checks still apply). Ranking only; breakdowns are shown for information and for index PUT options.">
      <Err error={r.error || d?.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Stocks scanned" value={`${d?.scanned ?? 0}/${d?.requested ?? "-"}`} sub={d?.as_of ?? ""} />
        <Stat label="Up breakouts" value={d?.breakout_up?.length ?? 0} cls="text-up" />
        <Stat label="Breakdowns" value={d?.breakdown?.length ?? 0} cls="text-down" />
        <Stat label="Advancing" value={d?.advancing_pct != null ? `${d.advancing_pct}%` : "-"} />
      </div>
      <Card title="Breaking out UP (close above the last 30-min high, above VWAP, trend and volume agree)">
        <Table cols={cols} rows={(d?.breakout_up ?? []).map((x: any) => row(x, "UP"))} empty="No stock is breaking out right now" />
      </Card>
      <Card title="Breaking DOWN">
        <Table cols={cols} rows={(d?.breakdown ?? []).map((x: any) => row(x, "DOWN"))} empty="No stock is breaking down right now" />
      </Card>
      <Card title="Near a breakout (4 of 6 checks, within 0.2% of the level)">
        <Table cols={cols} rows={(d?.near ?? []).map((x: any) => row(x, x.near))} empty="-" />
      </Card>
      <div className="text-xs text-slate-500">Feeding the trading scan: {(d?.feeding_trading_scan ?? []).join(", ") || "none"}</div>
    </Page>
  );
}
