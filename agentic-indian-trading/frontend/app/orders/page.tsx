"use client";
import { useApi } from "@/hooks/useApi";
import { Badge, Card, Err, Page, Table, fmtIST } from "@/components/ui";

const color = (s: string) => (s === "COMPLETE" ? "green" : s === "REJECTED" || s === "UNCERTAIN" ? "red" : s === "CANCELLED" ? "slate" : "amber") as any;
export default function Orders() {
  const o = useApi<any[]>("/api/orders?limit=200", 8000);
  return (
    <Page title="Order Management" sub="Every order sent to the broker or paper broker. Status comes from the broker's order book, never assumed.">
      <Err error={o.error} />
      <Card><Table cols={["Time (IST)", "Mode", "Order ID", "Symbol", "Side", "Qty", "Type", "Price", "Trigger", "Status", "Filled", "Avg price", "Purpose", "Message"]}
        rows={(o.data ?? []).map((r) => [fmtIST(r.ts, "utc"), <Badge key="m" color={r.mode === "LIVE_AUTONOMOUS" ? "red" : "blue"}>{r.mode}</Badge>, r.broker_order_id ?? "-", r.symbol,
          <b key="s" className={r.side === "BUY" ? "text-up" : "text-down"}>{r.side}</b>, r.qty, r.type, r.price ?? "-", r.trigger ?? "-",
          <Badge key="st" color={color(r.status)}>{r.status}</Badge>, r.filled, r.avg_price ? r.avg_price.toFixed(2) : "-", r.purpose, <span key="x" className="text-xs text-slate-400">{r.message}</span>])} empty="No orders yet" /></Card>
    </Page>
  );
}
