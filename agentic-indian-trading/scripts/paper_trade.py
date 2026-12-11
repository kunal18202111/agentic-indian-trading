"""Run the full agent loop in PAPER mode against the live feed, in the foreground (no dashboard needed).
Paper fills are simulated. Needs OWNER_PIN only to switch the mode programmatically; no real orders can occur.
  python scripts/paper_trade.py [--once]"""
import argparse, asyncio, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

from app.config import get_settings
from app.monitoring.logging_setup import setup_logging
from app.notifications.notifier import Notifier
from app.trading.runner import Runner
from app.trading.system import TradingSystem


async def main(once: bool):
    s = get_settings()
    setup_logging(s.log_level)
    system = TradingSystem(s)
    if not s.owner_pin:
        sys.exit("Set OWNER_PIN in .env first")
    system.modes.set_mode("PAPER", pin=s.owner_pin)
    print("PAPER mode (simulated orders, delayed unofficial data). Ctrl-C to stop.")
    if once:
        print(system.cycle()); return
    r = Runner(system, Notifier(s.telegram_bot_token, s.telegram_chat_id))
    r.start()
    try:
        while True:
            await asyncio.sleep(3600)
    except (KeyboardInterrupt, asyncio.CancelledError):
        await r.stop()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--once", action="store_true")
    try:
        asyncio.run(main(ap.parse_args().once))
    except KeyboardInterrupt:
        pass
