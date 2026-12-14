export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";
export const WS = API.replace(/^http/, "ws") + "/ws";

type PinAsker = (why: string) => Promise<string | null>;
let pinAsker: PinAsker | null = null;
export function registerPinAsker(f: PinAsker | null) { pinAsker = f; }
export function pin(): string {
  if (typeof window === "undefined") return "";
  return sessionStorage.getItem("owner_pin") ?? localStorage.getItem("owner_pin") ?? "";
}
/** remember=true keeps it on this device (localStorage); otherwise only for this tab (sessionStorage). */
export function setPin(v: string, remember = false) {
  sessionStorage.setItem("owner_pin", v);
  if (remember) localStorage.setItem("owner_pin", v); else localStorage.removeItem("owner_pin");
}
export function clearPin() { sessionStorage.removeItem("owner_pin"); localStorage.removeItem("owner_pin"); }

export async function get<T = any>(path: string, signal?: AbortSignal): Promise<T> {
  const r = await fetch(API + path, { cache: "no-store", signal });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? r.statusText);
  return r.json();
}
export async function send<T = any>(path: string, method: string, body?: unknown, needPin = true): Promise<T> {
  const once = async (): Promise<Response> => fetch(API + path, {
    method, headers: { "Content-Type": "application/json", ...(needPin ? { "X-Owner-Pin": pin() } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (needPin && !pin() && pinAsker) { const v = await pinAsker("This action needs your owner PIN."); if (!v) throw new Error("Cancelled: owner PIN not entered"); }
  let r = await once();
  if (needPin && r.status === 401 && pinAsker) {                  // wrong or expired PIN: ask again once, then retry
    clearPin();
    const v = await pinAsker("That PIN was not accepted. Enter the owner PIN again.");
    if (!v) throw new Error("Cancelled: owner PIN not entered");
    r = await once();
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? r.statusText));
  return data;
}
