"""Conversational trading research agent (LangGraph ReAct).

  export ANTHROPIC_API_KEY=...
  python agent.py

Ask things like:
  "what should I buy today?"
  "analyse TCS and give entry, SL and target"
  "backtest INFY"
  "take the TCS trade"   (records a PAPER trade only)
"""
import uuid

from langchain_anthropic import ChatAnthropic
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
try:
    from langchain.agents import create_agent as _make
    _KW = "system_prompt"
except ImportError:  # older versions
    from langgraph.prebuilt import create_react_agent as _make
    _KW = "prompt"

import config
from agent_tools import TOOLS

SYSTEM = f"""You are a research assistant for Indian (NSE) stock trading.
Capital is INR {config.CAPITAL:,.0f}; risk per trade is {config.RISK_PER_TRADE_PCT}% of capital.

Rules you must follow:
- Never state a price, indicator, stop-loss, target or quantity from memory. Get every
  number from the tools. For one stock call analyze_stock. For "what to buy" call
  scan_watchlist, then analyze_stock on the top BUY candidates.
- Buy/sell levels come from the tools only. Do not change the stop-loss or quantity
  to make a trade look better. Never suggest averaging down or removing a stop-loss.
- Explain each recommendation simply: trend, momentum, news, then entry, stop-loss,
  targets, quantity and the rupee risk. Mention the as_of date of the data.
- If action is WAIT or AVOID, say so and why. Saying "no trade today" is a good answer.
- Before recommending a stock for the first time, you may call backtest_stock and
  tell the user honestly if the average R is not positive.
- Only call paper_trade when the user clearly says to take the trade. It is simulated.
  You cannot place real orders.
- No guarantees of profit. Remind briefly that this is not financial advice and the
  user can lose money. Keep answers short and easy to read on a phone.
"""


def build_agent(model: str = "claude-sonnet-5-5"):
    llm = ChatAnthropic(model=model, temperature=0)
    return _make(llm, [tool(f) for f in TOOLS], checkpointer=MemorySaver(),
                 **{_KW: SYSTEM})


def main():
    agent = build_agent()
    cfg = {"configurable": {"thread_id": str(uuid.uuid4())}}
    print("Stock agent ready. Type 'quit' to exit.\n")
    while True:
        q = input("You: ").strip()
        if q.lower() in {"quit", "exit"}:
            break
        if not q:
            continue
        res = agent.invoke({"messages": [("user", q)]}, cfg)
        content = res["messages"][-1].content
        if isinstance(content, list):
            content = "".join(b.get("text", "") for b in content if isinstance(b, dict))
        print(f"\nAgent: {content}\n")


if __name__ == "__main__":
    main()
