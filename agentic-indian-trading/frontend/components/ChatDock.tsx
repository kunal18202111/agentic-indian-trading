"use client";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { get, send } from "@/services/api";

type Section = { title: string; lines: string[]; ok?: boolean };
type Msg = { id: number; who: "you" | "bot"; text: string; ok?: boolean; title?: string; sections?: Section[]; speech?: string; at: number; intent?: string };
type Playbook = { id: string; title: string; description: string; params?: Record<string, string>; custom?: boolean };

const STORE = "assistant.v3";           // v3: replies are no longer read aloud automatically
const TRADE_WORDS = /\b(buy|sell|short|take|place|enter|open|close|exit|square|flatten|trade)\b/i;   // trade commands wait for Send; questions auto-send
const LANGS = [["en-IN", "English (India)"], ["hi-IN", "हिन्दी"], ["en-US", "English (US)"], ["en-GB", "English (UK)"]];
const QUICK = ["Morning briefing", "What should I buy?", "Review my portfolio", "Risk check", "Why are we waiting?", "End-of-day review"];

const hasSR = () => typeof window !== "undefined" && !!((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition);
const hasTTS = () => typeof window !== "undefined" && "speechSynthesis" in window;
const clean = (t: string) => t.replace(/[✓✗⚠·|]/g, " ").replace(/Rs\s?/g, "rupees ").replace(/\s+/g, " ").trim();
const clock = (ms: number) => new Date(ms).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });

/** Trading assistant: chat + voice. One agent, many playbooks (morning briefing, pre-trade check, portfolio review ...).
 *  Voice in = the browser's SpeechRecognition (Chrome sends audio to Google's free speech service). Voice out = speechSynthesis (Google voices in Chrome).
 *  It answers from read-only tools; trade commands still go through the same guarded handlers as the buttons (PAPER only, owner PIN, every risk limit). */
export function ChatDock() {
  const [open, setOpen] = useState(false);
  const [big, setBig] = useState(false);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [speakOn, setSpeakOn] = useState(false);          // auto-read OFF by default: tap "read" on a reply to hear it
  const [lang, setLang] = useState("en-IN");
  const [rate, setRate] = useState(1.0);
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [voiceName, setVoiceName] = useState("");
  const [showSet, setShowSet] = useState(false);
  const [pbs, setPbs] = useState<Playbook[]>([]);
  const recRef = useRef<any>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const idRef = useRef(1);
  const [sr, setSr] = useState(false), [tts, setTts] = useState(false);

  useEffect(() => {
    setSr(hasSR()); setTts(hasTTS());
    try {
      const s = JSON.parse(localStorage.getItem(STORE) || "{}");
      if (s.msgs?.length) { setMsgs(s.msgs); idRef.current = Math.max(...s.msgs.map((m: Msg) => m.id)) + 1; }
      if (s.lang) setLang(s.lang); if (s.voiceName) setVoiceName(s.voiceName); if (s.rate) setRate(s.rate); if (typeof s.speakOn === "boolean") setSpeakOn(s.speakOn);
    } catch { /* first run */ }
  }, []);
  useEffect(() => { try { localStorage.setItem(STORE, JSON.stringify({ msgs: msgs.slice(-40), lang, voiceName, rate, speakOn })); } catch { /* storage full */ } }, [msgs, lang, voiceName, rate, speakOn]);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs, open, busy]);
  useEffect(() => {
    if (!hasTTS()) return;
    const load = () => setVoices(window.speechSynthesis.getVoices());
    load(); window.speechSynthesis.onvoiceschanged = load;
    return () => { window.speechSynthesis.onvoiceschanged = null; };
  }, []);
  useEffect(() => { if (open && !pbs.length) get("/api/assistant/playbooks").then((r: any) => setPbs(r.playbooks ?? [])).catch(() => {}); }, [open, pbs.length]);

  const pickVoice = useCallback(() => {
    const byName = voices.find(v => v.name === voiceName);
    if (byName) return byName;
    const base = lang.slice(0, 2);
    const mine = voices.filter(v => v.lang.replace("_", "-").toLowerCase().startsWith(base));
    return mine.find(v => /google/i.test(v.name) && v.lang.toLowerCase() === lang.toLowerCase()) || mine.find(v => /google/i.test(v.name)) || mine.find(v => v.lang.toLowerCase() === lang.toLowerCase()) || mine[0] || null;
  }, [voices, voiceName, lang]);

  const stopSpeaking = () => { if (hasTTS()) window.speechSynthesis.cancel(); setSpeaking(false); };
  const say = useCallback((t: string) => {
    if (!hasTTS() || !t) return;
    window.speechSynthesis.cancel();
    const parts = clean(t).split(/(?<=[.!?])\s+/).filter(Boolean);                // short chunks: Chrome stops long utterances after ~15 s
    const v = pickVoice();
    parts.forEach((p, i) => {
      const u = new SpeechSynthesisUtterance(p);
      if (v) { u.voice = v; u.lang = v.lang; } else u.lang = lang;
      u.rate = rate;
      if (i === 0) u.onstart = () => setSpeaking(true);
      if (i === parts.length - 1) { u.onend = () => setSpeaking(false); u.onerror = () => setSpeaking(false); }
      window.speechSynthesis.speak(u);
    });
  }, [pickVoice, lang, rate]);

  const push = (m: Omit<Msg, "id" | "at">) => setMsgs(a => [...a, { ...m, id: idRef.current++, at: Date.now() }]);

  async function submit(t: string) {
    const q = t.trim();
    if (!q || busy) return;
    setText(""); setBusy(true); push({ who: "you", text: q });
    let bot: Omit<Msg, "id" | "at">;
    try {
      const r = await send("/api/chat", "POST", { text: q });
      bot = { who: "bot", text: r.reply, ok: !!r.ok, title: r.title, sections: r.sections, speech: r.speech, intent: r.intent };
    } catch (e: any) { bot = { who: "bot", text: `Error: ${e?.message ?? e}`, ok: false }; }
    push(bot); setBusy(false);
    if (speakOn) say(bot.speech || bot.text.slice(0, 420));
  }

  function mic() {
    const SR: any = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SR) return;
    if (listening) { recRef.current?.stop(); return; }
    stopSpeaking();
    const r = new SR();
    r.lang = lang; r.interimResults = true; r.continuous = false; r.maxAlternatives = 1;
    let finalText = "";
    r.onresult = (e: any) => {
      const t = Array.from(e.results).map((x: any) => x[0].transcript).join(" ");
      setText(t);
      if (e.results[e.results.length - 1].isFinal) finalText = t;
    };
    r.onend = () => { setListening(false); if (finalText && !TRADE_WORDS.test(finalText)) submit(finalText); };
    r.onerror = (e: any) => { setListening(false); if (e?.error === "not-allowed") push({ who: "bot", text: "Microphone permission is blocked. Allow it in the browser's address bar and try again.", ok: false }); };
    recRef.current = r; setListening(true); r.start();
  }

  const clear = () => { stopSpeaking(); setMsgs([]); };
  const runPlaybook = (p: Playbook) => {
    if (p.id === "stock_view") { setText("What is your view on "); return; }                 // needs a symbol: let the user finish the sentence
    const q: Record<string, string> = { pre_trade_check: "Is it a good time to buy NIFTY call?", system_check: "Is everything running ok?", last_trade: "Why did the last trade lose?", golive_readiness: "Are we ready to go live?" };
    submit(q[p.id] ?? p.title);
  };
  const pauseNow = () => { if (window.confirm("Pause trading? No new entries; open positions keep their stops. Resuming needs your PIN on the dashboard.")) submit("pause trading"); };

  if (!open) return <button onClick={() => setOpen(true)} className="fixed bottom-5 right-5 z-40 flex items-center gap-2 rounded-full bg-sky-600 px-4 py-3 text-sm font-semibold text-white shadow-lg hover:bg-sky-500" aria-label="Open assistant"><span aria-hidden>💬</span> Assistant</button>;

  const dims = big ? "h-[80vh] w-[min(46rem,94vw)]" : "h-[36rem] w-[26rem] max-w-[94vw]";
  const sel = "rounded-md border border-line bg-bg px-2 py-1 text-xs";
  return (
    <div className={`fixed bottom-5 right-5 z-40 flex ${dims} flex-col overflow-hidden rounded-xl border border-line bg-panel shadow-2xl`} role="dialog" aria-label="Trading assistant">
      <div className="flex items-center gap-2 border-b border-line bg-slate-900/60 px-3 py-2">
        <div className="flex h-8 w-8 items-center justify-center rounded-full bg-sky-600 text-base" aria-hidden>🤖</div>
        <div className="leading-tight"><div className="text-sm font-semibold">Trading assistant</div><div className="text-[11px] text-slate-400">paper only · chat or voice</div></div>
        <div className="ml-auto flex items-center gap-1 text-slate-300">
          <button onClick={() => { setSpeakOn(!speakOn); if (speakOn) stopSpeaking(); }} className={`rounded px-1.5 py-1 text-sm hover:bg-slate-700 ${speakOn ? "" : "opacity-50"}`} title={speakOn ? "Auto-read replies: on" : "Auto-read replies: off (tap read under a reply to hear it)"} aria-label="toggle voice replies">{speakOn ? "🔊" : "🔇"}</button>
          <button onClick={() => setShowSet(!showSet)} className="rounded px-1.5 py-1 text-sm hover:bg-slate-700" title="Voice settings" aria-label="voice settings">⚙️</button>
          <button onClick={() => setBig(!big)} className="rounded px-1.5 py-1 text-sm hover:bg-slate-700" title={big ? "Smaller" : "Larger"} aria-label="resize">{big ? "🗗" : "🗖"}</button>
          <button onClick={() => { setOpen(false); stopSpeaking(); }} className="rounded px-1.5 py-1 text-sm hover:bg-slate-700" aria-label="close">✕</button>
        </div>
      </div>

      {showSet && (
        <div className="space-y-2 border-b border-line bg-slate-900/40 p-3 text-xs text-slate-300">
          <label className="flex items-center justify-between gap-2">Speak / listen language
            <select className={sel} value={lang} onChange={e => { setLang(e.target.value); setVoiceName(""); }}>{LANGS.map(([c, n]) => <option key={c} value={c}>{n}</option>)}</select></label>
          <label className="flex items-center justify-between gap-2">Voice
            <select className={`${sel} max-w-[14rem]`} value={voiceName} onChange={e => setVoiceName(e.target.value)}>
              <option value="">Auto (prefers Google voices)</option>
              {voices.filter(v => v.lang.toLowerCase().startsWith(lang.slice(0, 2))).map(v => <option key={v.name} value={v.name}>{v.name}</option>)}</select></label>
          <label className="flex items-center justify-between gap-2">Speed {rate.toFixed(1)}x
            <input type="range" min={0.7} max={1.4} step={0.1} value={rate} onChange={e => setRate(Number(e.target.value))} /></label>
          <div className="flex gap-2"><button className="rounded bg-slate-700 px-2 py-1" onClick={() => say("Hello. I am your trading assistant. Ask me for a morning briefing or a risk check.")}>Test voice</button>
            <button className="rounded bg-slate-700 px-2 py-1" onClick={clear}>Clear chat</button></div>
          <div className="text-[11px] text-slate-500">Voice input uses your browser&apos;s speech recognition. In Chrome that is Google&apos;s free service, so your voice is sent to Google. {!sr && "This browser has no speech recognition: use Chrome or Edge for the microphone. "}{!tts && "No speech output in this browser."}</div>
        </div>
      )}

      <div className="flex-1 space-y-3 overflow-y-auto p-3 text-sm" aria-live="polite">
        {!msgs.length && (
          <div className="rounded-lg bg-slate-800/60 p-3 text-slate-200">
            <div className="mb-1 font-medium">Hi, I&apos;m your trading assistant.</div>
            <div className="text-xs text-slate-400">Ask in plain words or tap a playbook. I can brief you, check a trade before you take it, review your book and explain why the system is waiting. I can also place <b>paper</b> trades by command (&quot;buy NIFTY call&quot;); every risk limit still applies. I cannot go live.</div>
          </div>)}
        {msgs.map(m => (
          <div key={m.id} className={`flex ${m.who === "you" ? "justify-end" : "justify-start"}`}>
            <div className={`max-w-[92%] rounded-xl px-3 py-2 ${m.who === "you" ? "bg-sky-700 text-white" : m.ok === false ? "bg-red-950/60 text-red-100" : "bg-slate-800 text-slate-100"}`}>
              {m.sections?.length ? (
                <div className="space-y-2">
                  <div className="text-xs font-semibold uppercase tracking-wide text-sky-300">{m.title}</div>
                  {m.sections.map((s, i) => (
                    <details key={i} open={i < 2} className="rounded-md bg-slate-900/60 px-2 py-1">
                      <summary className={`cursor-pointer text-xs font-medium ${s.ok === false ? "text-amber-300" : "text-slate-200"}`}>{s.title}</summary>
                      <ul className="mt-1 space-y-1 text-xs text-slate-300">{s.lines.map((l, j) => <li key={j}>{l}</li>)}</ul>
                    </details>))}
                </div>) : <div className="whitespace-pre-wrap">{m.text}</div>}
              <div className="mt-1 flex items-center gap-2 text-[10px] text-slate-400">
                <span>{clock(m.at)}</span>
                {m.who === "bot" && tts && <button className="hover:text-white" onClick={() => say(m.speech || m.text.slice(0, 420))} aria-label="read aloud">🔊 read</button>}
              </div>
            </div>
          </div>))}
        {busy && <div className="flex items-center gap-1 text-xs text-slate-400"><span className="animate-pulse">●</span><span className="animate-pulse [animation-delay:150ms]">●</span><span className="animate-pulse [animation-delay:300ms]">●</span> working</div>}
        <div ref={endRef} />
      </div>

      <div className="border-t border-line px-3 pt-2">
        <div className="flex gap-1.5 overflow-x-auto pb-2" aria-label="playbooks">
          {(pbs.length ? pbs.map(p => ({ label: p.title, run: () => runPlaybook(p), custom: p.custom })) : QUICK.map(q => ({ label: q, run: () => submit(q), custom: false }))).map(c => (
            <button key={c.label} onClick={c.run} disabled={busy} className={`shrink-0 rounded-full border px-2.5 py-1 text-[11px] hover:bg-slate-700 disabled:opacity-40 ${c.custom ? "border-emerald-600 text-emerald-300" : "border-line text-slate-300"}`}>{c.label}</button>))}
          <button onClick={() => submit("What should I buy?")} disabled={busy} className="shrink-0 rounded-full border border-line px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-700 disabled:opacity-40">What should I buy?</button>
          <button onClick={pauseNow} disabled={busy} className="shrink-0 rounded-full border border-red-700 px-2.5 py-1 text-[11px] text-red-300 hover:bg-red-950 disabled:opacity-40">Pause trading</button>
        </div>
      </div>
      <form onSubmit={e => { e.preventDefault(); submit(text); }} className="flex items-center gap-2 px-3 pb-3">
        {sr && <button type="button" onClick={mic} className={`relative flex h-9 w-9 shrink-0 items-center justify-center rounded-full ${listening ? "bg-red-600" : "bg-slate-700 hover:bg-slate-600"}`} title={listening ? "Stop listening" : "Speak"} aria-label="microphone">
          {listening && <span className="absolute inset-0 animate-ping rounded-full bg-red-500/50" />}<span className="relative">🎤</span></button>}
        <input value={text} onChange={e => setText(e.target.value)} placeholder={listening ? "Listening…" : "Ask anything, or say a command"} className="min-w-0 flex-1 rounded-full border border-line bg-bg px-3 py-2 text-sm outline-none focus:border-sky-500" aria-label="message" />
        {speaking && <button type="button" onClick={stopSpeaking} className="shrink-0 rounded-full bg-amber-600 px-2 py-2 text-xs" aria-label="stop speaking">⏹</button>}
        <button disabled={busy || !text.trim()} className="shrink-0 rounded-full bg-sky-600 px-4 py-2 text-sm font-medium disabled:opacity-40">Send</button>
      </form>
    </div>
  );
}
