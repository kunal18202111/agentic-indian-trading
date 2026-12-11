"use client";
import { useEffect, useState } from "react";
import { WS } from "@/services/api";

export function useLive() {
  const [live, setLive] = useState<any>(null);
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    let ws: WebSocket | null = null; let stop = false; let timer: any;
    const open = () => {
      ws = new WebSocket(WS);
      ws.onopen = () => setConnected(true);
      ws.onmessage = (m) => setLive(JSON.parse(m.data));
      ws.onclose = () => { setConnected(false); if (!stop) timer = setTimeout(open, 3000); };
    };
    open();
    return () => { stop = true; clearTimeout(timer); ws?.close(); };
  }, []);
  return { live, connected };
}
