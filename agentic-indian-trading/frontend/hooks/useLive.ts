"use client";
import React, { createContext, useContext, useEffect, useRef, useState } from "react";
import { WS } from "@/services/api";

type LiveCtx = { live: any; connected: boolean; lastFrameAt: number | null };
const Ctx = createContext<LiveCtx>({ live: null, connected: false, lastFrameAt: null });

/** One shared WebSocket for the whole app (it used to open one per page + one in the header). Frames are MERGED:
 *  the server sends a light price frame every ~250 ms and a full snapshot every second. Reconnects with backoff. */
export function LiveProvider({ children }: { children: React.ReactNode }) {
  const [live, setLive] = useState<any>(null);
  const [connected, setConnected] = useState(false);
  const [lastFrameAt, setLastFrameAt] = useState<number | null>(null);
  const pending = useRef<any>(null);
  useEffect(() => {
    let ws: WebSocket | null = null, stop = false, timer: any, tries = 0, raf = 0;
    const flush = () => { raf = 0; const f = pending.current; pending.current = null;
      if (f) { setLive((p: any) => ({ ...(p ?? {}), ...f })); setLastFrameAt(Date.now()); } };
    const open = () => {
      ws = new WebSocket(WS);
      ws.onopen = () => { tries = 0; setConnected(true); };
      ws.onmessage = (m) => {
        try { pending.current = { ...(pending.current ?? {}), ...JSON.parse(m.data) }; } catch { return; }
        if (!raf) raf = requestAnimationFrame(flush);          // at most one render per animation frame
      };
      ws.onerror = () => ws?.close();
      ws.onclose = () => { setConnected(false); if (!stop) timer = setTimeout(open, Math.min(10000, 500 * 2 ** tries++)); };
    };
    open();
    const vis = () => { if (document.visibilityState === "visible" && (!ws || ws.readyState > 1) && !stop) { clearTimeout(timer); open(); } };
    document.addEventListener("visibilitychange", vis);
    return () => { stop = true; clearTimeout(timer); document.removeEventListener("visibilitychange", vis); if (raf) cancelAnimationFrame(raf); ws?.close(); };
  }, []);
  return React.createElement(Ctx.Provider, { value: { live, connected, lastFrameAt } }, children);
}

export function useLive() { return useContext(Ctx); }
