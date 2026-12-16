"""Remote control from your phone while you are in calls: a Telegram bot that answers ONLY the owner's chat (TELEGRAM_CHAT_ID).

Commands (deliberately one-directional - they can only REDUCE risk or read state; nothing here can raise the mode, enable live
trading or place a new entry. Raising the mode still needs the dashboard + owner PIN):
  /status    mode, kill switch, P&L, open positions, feed health
  /positions open equity + option positions with unrealised P&L
  /pnl       today's realised + unrealised P&L
  /report    the end-of-day report, now
  /pause     kill switch ON: no new entries (exits keep running)
  /flatten   kill switch ON + close every paper equity AND option position now
  /help

Safety: messages from any other chat are ignored; commands older than the bot's start (a backlog after a restart) are never executed,
so an old /flatten cannot fire hours later. Failures never affect trading."""
from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Callable, Dict, Optional

log = logging.getLogger("telegram")


class _Resp:
    def __init__(self, body: bytes):
        self._b = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self) -> bytes:
        return self._b


def _httpx_open(url: str, data: bytes, timeout: float = 30.0) -> _Resp:
    """POST with HARD per-phase limits (connect 5 s, read = timeout). urllib's single `timeout` is per socket operation, so a stalled
    DNS/connect/TLS step could hang a poll far past the caller's guard, leaving an orphaned thread behind every retry."""
    import httpx
    r = httpx.post(url, content=data, headers={"content-type": "application/x-www-form-urlencoded"},
                   timeout=httpx.Timeout(connect=5.0, read=timeout, write=5.0, pool=5.0))
    return _Resp(r.content)

HELP = ("Commands:\n/status - mode, P&L, positions, feed\n/positions - open positions\n/pnl - today's P&L\n"
        "/report - end-of-day report now\n/pause - stop NEW entries (exits keep running)\n"
        "/flatten - stop + close ALL paper equity and option positions now\n\n"
        "Resuming or changing the mode needs the dashboard and your PIN (by design).")


class TelegramControl:
    def __init__(self, token: Optional[str], chat_id: Optional[str], handlers: Dict[str, Callable[[], str]],
                 opener: Callable = _httpx_open, clock: Callable[[], float] = time.time):
        self.token, self.chat_id = (token or "").strip(), str(chat_id or "").strip()
        self.handlers = dict(handlers)
        self.handlers.setdefault("help", lambda: HELP)
        self.handlers.setdefault("start", lambda: HELP)
        self.opener, self.clock = opener, clock
        self.started = clock()
        self.offset: Optional[int] = None
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def _call(self, method: str, params: dict, timeout: float) -> dict:
        body = urllib.parse.urlencode(params).encode()
        with self.opener(f"https://api.telegram.org/bot{self.token}/{method}", body, timeout=timeout) as r:
            return json.loads(r.read().decode())

    def reply(self, text: str) -> None:
        try:
            self._call("sendMessage", {"chat_id": self.chat_id, "text": text[:4000]}, 10)
        except Exception as e:
            self.last_error = f"send: {e}"
            log.warning("telegram reply failed: %s", e)

    def poll_once(self, wait_s: int = 20) -> int:
        """One long-poll. Returns the number of commands executed."""
        if not self.enabled:
            return 0
        params = {"timeout": wait_s, "allowed_updates": json.dumps(["message"])}
        if self.offset is not None:
            params["offset"] = self.offset
        try:
            data = self._call("getUpdates", params, wait_s + 10)
        except Exception as e:
            self.last_error = f"poll: {e}"
            raise
        if not data.get("ok", True):                        # httpx does not raise on 4xx (409 = another poller, 401 = bad token): back off instead of spinning
            self.last_error = f"poll: {data.get('error_code')} {data.get('description')}"
            raise RuntimeError(self.last_error)
        self.last_error = ""
        done = 0
        for upd in data.get("result", []):
            self.offset = int(upd["update_id"]) + 1
            msg = upd.get("message") or {}
            chat = str((msg.get("chat") or {}).get("id", ""))
            text = (msg.get("text") or "").strip()
            log.info("telegram update %s from chat %s", upd.get("update_id"), chat)
            if chat != self.chat_id:
                log.warning("telegram: ignored a message from chat %s (not the owner)", chat)
                continue
            if float(msg.get("date", 0)) < self.started - 5:
                continue                                    # backlog from before this start: never execute stale commands
            if not text.startswith("/"):
                self.reply("Send /help for the commands.")
                continue
            cmd = text[1:].split()[0].split("@")[0].lower()
            log.info("telegram command /%s received", cmd)
            fn = self.handlers.get(cmd)
            if fn is None:
                self.reply(f"Unknown command /{cmd}.\n\n{HELP}")
                continue
            try:
                out = fn()
            except Exception as e:
                log.exception("telegram command /%s failed", cmd)
                out = f"/{cmd} failed: {type(e).__name__}: {str(e)[:200]}"
            self.reply(out)
            log.info("telegram command /%s answered (%d chars)%s", cmd, len(out or ""), f"; last_error={self.last_error}" if self.last_error else "")
            done += 1
        return done


def rupees(x: float) -> str:
    return f"Rs {x:+,.0f}"


def build_eod_report(status: dict, trades: list, opt_totals: Optional[dict], now: datetime) -> str:
    """Plain-text end-of-day report. `trades` are journal rows closed today (need symbol, strategy, net_pnl)."""
    lines = [f"End of day {now:%a %d %b} - mode {status.get('mode')}"]
    n = len(trades)
    if n:
        wins = sum(1 for t in trades if t["net_pnl"] > 0)
        net = sum(t["net_pnl"] for t in trades)
        lines.append(f"Equity: {n} trade(s), {wins} win / {n - wins} loss, net {rupees(net)} after charges")
        for t in trades[:10]:
            lines.append(f"  {t['symbol']} ({t['strategy']}) {rupees(t['net_pnl'])}")
    else:
        lines.append("Equity: no trades today")
    if opt_totals:
        lines.append(f"Options: {opt_totals.get('closed_today', 0)} closed, today {rupees(opt_totals.get('today', 0.0))}, "
                     f"still open {opt_totals.get('open_positions', 0)}")
    lines.append(f"Equity curve: {status.get('equity', 0):,.0f} (capital {status.get('capital', 0):,.0f}), week {rupees(status.get('week_pnl', 0.0))}")
    if status.get("open_positions"):
        lines.append(f"WARNING: {status['open_positions']} equity position(s) still open after the session - check the dashboard")
    if status.get("halted"):
        lines.append("A risk limit halted new entries today.")
    if status.get("kill_switch"):
        lines.append(f"Kill switch is ON ({(status['kill_switch'] or {}).get('reason', '')}). Release it from the dashboard to trade tomorrow.")
    return "\n".join(lines)
