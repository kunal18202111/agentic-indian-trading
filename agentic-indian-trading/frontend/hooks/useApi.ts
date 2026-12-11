"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { get } from "@/services/api";

const CACHE_TTL_MS = 24 * 3600 * 1000;
function readCache<T>(path: string): { data: T; at: number } | null {
  try {
    const raw = typeof window === "undefined" ? null : localStorage.getItem("api:" + path);
    if (!raw) return null;
    const o = JSON.parse(raw);
    return Date.now() - o.at < CACHE_TTL_MS ? o : null;
  } catch { return null; }
}

/**
 * Polling data hook built for flaky feeds:
 *  - last good response is cached in localStorage, so a page opens with data instantly instead of blank,
 *  - a failed refresh keeps showing the previous data (error + `stale` are reported alongside, never instead),
 *  - failures back off exponentially (up to 60 s) so a rate-limited API is not hammered,
 *  - polling pauses while the tab is hidden and refreshes immediately when it becomes visible,
 *  - in-flight requests are aborted on unmount / path change.
 */
export function useApi<T = any>(path: string, everyMs = 5000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const fails = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const alive = useRef(true);
  const inflight = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    inflight.current?.abort();
    const ac = new AbortController();
    inflight.current = ac;
    try {
      const d = await get<T>(path, ac.signal);
      if (!alive.current) return;
      fails.current = 0;
      setData(d); setError(null); setUpdatedAt(Date.now()); setLoading(false);
      try { localStorage.setItem("api:" + path, JSON.stringify({ at: Date.now(), data: d })); } catch { /* quota: ignore */ }
    } catch (e: any) {
      if (!alive.current || e?.name === "AbortError") return;
      fails.current += 1;
      setError(e?.message ?? "request failed"); setLoading(false);
    }
  }, [path]);

  useEffect(() => {
    alive.current = true;
    const c = readCache<T>(path);
    if (c) { setData(c.data); setUpdatedAt(c.at); setLoading(false); } else { setData(null); setUpdatedAt(null); setLoading(true); }
    const tick = async () => {
      if (!alive.current) return;
      if (typeof document === "undefined" || !document.hidden) await load();
      if (!everyMs || !alive.current) return;
      const wait = Math.min(60000, everyMs * 2 ** Math.min(fails.current, 5));
      timer.current = setTimeout(tick, wait);
    };
    tick();
    const onVis = () => { if (!document.hidden) { if (timer.current) clearTimeout(timer.current); tick(); } };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      alive.current = false; inflight.current?.abort();
      if (timer.current) clearTimeout(timer.current);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [load, path, everyMs]);

  const stale = !!data && !!error;
  return { data, error, stale, loading, updatedAt, reload: load };
}
