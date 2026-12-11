import type { Config } from "tailwindcss";
const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: { extend: { colors: { bg: "#0b0f17", panel: "#121826", line: "#222c3f", up: "#22c55e", down: "#ef4444", warn: "#f59e0b" } } },
  plugins: [],
};
export default config;
