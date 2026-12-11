Suggested Grafana/Prometheus alerts (metrics exposed at /metrics):
- trading_kill_switch == 1              -> emergency stop engaged
- trading_halted == 1                   -> a risk limit tripped or reconciliation failed
- trading_audit_intact == 0             -> audit hash chain broken: stop and investigate
- trading_agent_error{...} == 1 for 10m -> an agent keeps failing
- absent(trading_equity_inr) for 5m     -> backend down
