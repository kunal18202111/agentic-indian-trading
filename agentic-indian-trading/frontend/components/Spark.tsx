export function Spark({ values, height = 80 }: { values: number[]; height?: number }) {
  if (values.length < 2) return <div className="py-6 text-center text-sm text-slate-500">Not enough equity history yet</div>;
  const min = Math.min(...values), max = Math.max(...values), w = 600;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * w},${height - ((v - min) / (max - min || 1)) * (height - 6) - 3}`).join(" ");
  return (<svg viewBox={`0 0 ${w} ${height}`} className="w-full" preserveAspectRatio="none"><polyline points={pts} fill="none" stroke="#38bdf8" strokeWidth="2" /></svg>);
}
