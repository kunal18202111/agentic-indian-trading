"use client";
import { useCallback, useEffect, useState } from "react";
import { get } from "@/services/api";

export function useApi<T = any>(path: string, everyMs = 5000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    try { setData(await get<T>(path)); setError(null); } catch (e: any) { setError(e.message); }
  }, [path]);
  useEffect(() => { load(); if (!everyMs) return; const t = setInterval(load, everyMs); return () => clearInterval(t); }, [load, everyMs]);
  return { data, error, reload: load };
}
