"use client";
import React, { useEffect, useRef, useState } from "react";
import { send } from "@/services/api";

type Msg = { who: "you" | "bot"; text: string; ok?: boolean };
const READ_ONLY = /\b(positions?|status|p&l|pnl|help)\b/i;

/** Chat + voice command box. Text goes to POST /api/chat (owner PIN, PAPER only, same guards as the buttons).
 *  Voice uses the browser's speech recognition; it only auto-sends read-only questions, trade commands wait for Send. */
export function ChatDock() {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const [speak, setSpeak] = useState(true);
  const [msgs, setMsgs] = useState<Msg[]>([{ who: "bot", text: 'Paper trading assistant. Try "take a trade in options", "buy 10 RELIANCE", "close options", "show positions". Say "help" for more.' }]);
  const recRef = useRef<any>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const SR: any = typeof window !== "undefined" ? ((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition) : null;

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs, open]);

  async function submit(t: string) {
    const q = t.trim();
    if (!q || busy) return;
    setText(""); setBusy(true);
    setMsgs(m => [...m, { who: "you", text: q }]);
    let reply = "", ok = false;
    try {
      const r = await send("/api/chat", "POST", { text: q });
      reply = r.reply; ok = !!r.ok;
    } catch (e: any) { reply = `Error: ${e?.message ?? e}`; }
    setMsgs(m => [...m, { who: "bot", text: reply, ok }]);
    setBusy(false);
    if (speak && typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(new SpeechSynthesisUtterance(reply.slice(0, 220)));
    }
  }

  function mic() {
    if (!SR) return;
    if (listening) { recRef.current?.stop(); return; }
    const r = new SR();
    r.lang = "en-IN"; r.interimResults = true; r.continuous = false;
    r.onresult = (e: any) => {
      const t = Array.from(e.results).map((x: any) => x[0].transcript).join(" ");
      setText(t);
      if (e.results[e.results.length - 1].isFinal && READ_ONLY.test(t)) submit(t);
    };
    r.onend = () => setListening(false);
    r.onerror = () => setListening(false);
    recRef.current = r; setListening(true); r.start();
  }

  if (!open) return <button onClick={() => setOpen(true)} className="fixed bottom-5 right-5 z-40 rounded-full bg-sky-600 px-4 py-3 text-sm font-semibold text-white shadow-lg hover:bg-sky-500">💬 Assistant</button>;
  return (
    <div className="fixed bottom-5 right-5 z-40 flex h-[28rem] w-[22rem] flex-col rounded-lg border border-line bg-panel shadow-2xl">
      <div className="flex items-center gap-2 border-b border-line px-3 py-2 text-sm">
        <b>Trade assistant</b><span className="text-xs text-slate-400">paper only</span>
        <label className="ml-auto flex items-center gap-1 text-xs text-slate-400"><input type="checkbox" checked={speak} onChange={e => setSpeak(e.target.checked)} />voice reply</label>
        <button onClick={() => setOpen(false)} className="text-slate-400 hover:text-white" aria-label="close">✕</button>
      </div>
      <div className="flex-1 space-y-2 overflow-y-auto p-3 text-sm">
        {msgs.map((m, i) => <div key={i} className={m.who === "you" ? "text-right" : ""}>
          <span className={`inline-block max-w-[90%] rounded-md px-2 py-1 text-left ${m.who === "you" ? "bg-sky-700" : m.ok === false ? "bg-red-950/60 text-red-200" : "bg-slate-800"}`}>{m.text}</span></div>)}
        {busy && <div className="text-xs text-slate-400">working…</div>}
        <div ref={endRef} />
      </div>
      <form onSubmit={e => { e.preventDefault(); submit(text); }} className="flex gap-2 border-t border-line p-2">
        {SR && <button type="button" onClick={mic} className={`rounded-md px-2 ${listening ? "bg-red-600" : "bg-slate-700"}`} title="Speak a command (trades wait for Send)" aria-label="microphone">🎤</button>}
        <input value={text} onChange={e => setText(e.target.value)} placeholder={listening ? "listening…" : "e.g. take a trade in options"} className="min-w-0 flex-1 rounded-md border border-line bg-bg px-2 py-1 text-sm" />
        <button disabled={busy || !text.trim()} className="rounded-md bg-sky-600 px-3 text-sm disabled:opacity-40">Send</button>
      </form>
    </div>
  );
}
