export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";
export const WS = API.replace(/^http/, "ws") + "/ws";

export function pin(): string {
  return typeof window === "undefined" ? "" : sessionStorage.getItem("owner_pin") ?? "";
}
export function setPin(v: string) { sessionStorage.setItem("owner_pin", v); }

export async function get<T = any>(path: string, signal?: AbortSignal): Promise<T> {
  const r = await fetch(API + path, { cache: "no-store", signal });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? r.statusText);
  return r.json();
}
export async function send<T = any>(path: string, method: string, body?: unknown, needPin = true): Promise<T> {
  const r = await fetch(API + path, {
    method, headers: { "Content-Type": "application/json", ...(needPin ? { "X-Owner-Pin": pin() } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? r.statusText));
  return data;
}
