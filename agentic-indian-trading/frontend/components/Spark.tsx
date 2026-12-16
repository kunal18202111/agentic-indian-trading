import { inr } from "@/components/ui";

/** Equity curve with a start/low/high/latest legend so the line has a scale (the bare line had no axes). */
export function Spark({ values, height = 110 }: { values: number[]; height?: number }) {
  if (values.length < 2) return <div className="py-6 text-center text-sm text-slate-500">Not enough equity history yet</div>;
  const min = Math.min(...values), max = Math.max(...values), w = 600, first = values[0], last = values[values.length - 1];
  const y = (v: number) => height - ((v - min) / (max - min || 1)) * (height - 10) - 5;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * w},${y(v)}`).join(" ");
  const up = last >= first;
  return (
    <div>
      <svg viewBox={`0 0 ${w} ${height}`} className="w-full" preserveAspectRatio="none" role="img" aria-label="equity curve">
        <line x1="0" x2={w} y1={y(first)} y2={y(first)} stroke="#475569" strokeDasharray="4 4" strokeWidth="1" />
        <polyline points={`0,${height} ${pts} ${w},${height}`} fill={up ? "rgba(34,197,94,0.10)" : "rgba(239,68,68,0.10)"} stroke="none" />
        <polyline points={pts} fill="none" stroke={up ? "#22c55e" : "#f87171"} strokeWidth="2" vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-400">
        <span>Start <b className="text-slate-200">{inr(first)}</b></span><span>Low <b className="text-slate-200">{inr(min)}</b></span>
        <span>High <b className="text-slate-200">{inr(max)}</b></span>
        <span>Now <b className={up ? "text-up" : "text-down"}>{inr(last)}</b> ({last - first >= 0 ? "+" : ""}{inr(last - first)} since start)</span>
        <span className="text-slate-600">dashed line = starting equity</span>
      </div>
    </div>
  );
}
