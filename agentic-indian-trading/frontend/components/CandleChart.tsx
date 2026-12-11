"use client";
import { createChart, ColorType, IChartApi, LineStyle } from "lightweight-charts";
import { useEffect, useRef } from "react";

export type Levels = { support?: number[]; resistance?: number[]; signal?: { entry: number; stop: number; target: number; strategy?: string } | null;
  position?: { entry: number; stop: number; target: number } | null };

const base = (el: HTMLElement, height: number, showTime: boolean) => createChart(el, { height, width: el.clientWidth,
  layout: { background: { type: ColorType.Solid, color: "#121826" }, textColor: "#94a3b8" },
  grid: { vertLines: { color: "#1b2438" }, horzLines: { color: "#1b2438" } },
  timeScale: { timeVisible: true, secondsVisible: false, visible: showTime }, rightPriceScale: { minimumWidth: 70 } });

export function CandleChart({ bars, levels, showBands = true }: { bars: any[]; levels?: Levels; showBands?: boolean }) {
  const main = useRef<HTMLDivElement>(null), rsiEl = useRef<HTMLDivElement>(null), macdEl = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!main.current || !rsiEl.current || !macdEl.current) return;
    const off = 5.5 * 3600;                                   // axis in IST
    const t = (x: number) => (x + off) as any;
    const c = base(main.current, 380, false), r = base(rsiEl.current, 110, false), m = base(macdEl.current, 120, true);
    const charts: IChartApi[] = [c, r, m];
    const cs = c.addCandlestickSeries({ upColor: "#22c55e", downColor: "#ef4444", borderVisible: false, wickUpColor: "#22c55e", wickDownColor: "#ef4444" });
    cs.setData(bars.map((b) => ({ time: t(b.time), open: b.open, high: b.high, low: b.low, close: b.close })));
    const line = (ch: IChartApi, key: string, color: string, w: 1 | 2 = 1, dash = false) => {
      const s = ch.addLineSeries({ color, lineWidth: w, priceLineVisible: false, lastValueVisible: false, lineStyle: dash ? LineStyle.Dotted : LineStyle.Solid });
      s.setData(bars.filter((b) => b[key] != null).map((b) => ({ time: t(b.time), value: b[key] }))); return s; };
    line(c, "ema9", "#38bdf8"); line(c, "ema20", "#f59e0b"); line(c, "vwap", "#a78bfa", 2);
    if (showBands) { line(c, "bb_up", "#475569", 1, true); line(c, "bb_lo", "#475569", 1, true); }
    const pl = (price: number, color: string, title: string, style = LineStyle.Dashed) =>
      cs.createPriceLine({ price, color, lineWidth: 1, lineStyle: style, axisLabelVisible: true, title });
    (levels?.support ?? []).forEach((p, i) => pl(p, "#16a34a", `S${i + 1}`, LineStyle.Dotted));
    (levels?.resistance ?? []).forEach((p, i) => pl(p, "#dc2626", `R${i + 1}`, LineStyle.Dotted));
    const tr = levels?.position ?? levels?.signal;
    if (tr) { const tag = levels?.position ? "POS" : "SIG"; pl(tr.entry, "#e2e8f0", `${tag} entry`, LineStyle.Solid); pl(tr.stop, "#ef4444", `${tag} stop`); pl(tr.target, "#22c55e", `${tag} target`); }
    // RSI pane
    const rs = line(r, "rsi", "#f472b6", 2);
    [70, 30].forEach((v) => rs.createPriceLine({ price: v, color: "#64748b", lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: String(v) }));
    // MACD pane
    const hist = m.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
    hist.setData(bars.filter((b) => b.macd_hist != null).map((b) => ({ time: t(b.time), value: b.macd_hist, color: b.macd_hist >= 0 ? "#16a34a" : "#dc2626" })));
    line(m, "macd", "#38bdf8"); line(m, "macd_sig", "#f59e0b");
    // keep the three panes scrolled/zoomed together
    let busy = false;
    charts.forEach((src) => src.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (busy || !range) return; busy = true; charts.forEach((o) => o !== src && o.timeScale().setVisibleLogicalRange(range)); busy = false; }));
    c.timeScale().fitContent();
    const onResize = () => charts.forEach((ch, i) => ch.applyOptions({ width: [main, rsiEl, macdEl][i].current!.clientWidth }));
    window.addEventListener("resize", onResize);
    return () => { window.removeEventListener("resize", onResize); charts.forEach((ch) => ch.remove()); };
  }, [bars, levels, showBands]);
  return (<div className="w-full space-y-1">
    <div ref={main} className="w-full" />
    <div className="px-1 text-[11px] text-slate-500">RSI (14) · pink · 70/30 lines</div><div ref={rsiEl} className="w-full" />
    <div className="px-1 text-[11px] text-slate-500">MACD · blue = MACD, amber = signal, bars = histogram</div><div ref={macdEl} className="w-full" /></div>);
}
