# Custom playbooks

Drop a `*.json` file here to teach the assistant a new routine. It is loaded on the next backend start.

    {"id": "my_playbook", "title": "My playbook", "description": "what it does",
     "triggers": ["regex that matches what you will say"],
     "params": {"index": "NIFTY"},                       # optional defaults; {index} and {direction} can be used in step args
     "steps": [{"tool": "market_overview"}, {"tool": "check_trade", "args": {"index": "{index}", "direction": "UP"}}]}

Allowed tools (all read-only): market_overview, index_research, recommendations, positions, pnl_today, risk_status, trade_log_today, check_trade.
A file with an unknown tool or a bad id is ignored. Playbooks can look and explain; they cannot place or change anything.
