# Agentic Indian Trading

> ## ⚠️ Disclaimer — read first
> This is a personal research and **paper-trading** project. It generates its own **BUY / SELL / WAIT recommendations** (Desk page, `/api/recommendations`, chat) from transparent rules, with entry, stop, targets and the reasons behind each. It is the system's opinion for its owner, built by an individual; it is **not a SEBI-registered investment adviser**, and the calls can be wrong.
> - **No edge is claimed or proven.** Paper results so far do not show a profitable strategy; past or simulated performance does not predict future results.
> - Option premiums in paper mode are **model prices** (Black-Scholes), not real quotes. The free Yahoo data feed is unofficial, about 1–2 s delayed, and unsuitable for real money.
> - Trading in equities and derivatives can lose more than you invest. If you enable live trading you do so entirely **at your own risk**; the authors accept no liability for any loss.
> - You are responsible for complying with SEBI/exchange rules, your broker's API terms and data-licensing terms.
> - Never expose the dashboard publicly with a weak login, and never commit `.env` or broker keys.
> - Licensed under the [MIT License](LICENSE) — provided "as is", without warranty.
A personal multi-agent platform for NSE research, signals and **paper** trading (FastAPI + LangGraph backend, Next.js dashboard, optional broker adapters).

The full documentation is in [agentic-indian-trading/README.md](agentic-indian-trading/README.md).
