# legacy_v1: archived, not used

This is the first-generation prototype (flat scripts, JSON/CSV state). It is **superseded** by `../agentic-indian-trading`,
which is the only code path that is developed, tested and run. Nothing in the live system imports from here.

Kept only for reference. Known problems that the new package fixes: `groww_broker.py` places GTT stops and assumes sells fill,
`paper.py` uses a different cost model from the backtester, state lives in `state.json`/CSV with relative paths and no locking.
Do not run `auto.py` or `live.py`.
