"""Owner notifications: macOS banner (local) and Telegram (optional). Failures never affect trading."""
from __future__ import annotations

import logging
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import deque
from typing import Deque, Dict, Optional

log = logging.getLogger("notify")


class Notifier:
    def __init__(self, telegram_token: Optional[str] = None, telegram_chat: Optional[str] = None, desktop: bool = True):
        self.token, self.chat, self.desktop = telegram_token, telegram_chat, desktop
        self.recent: Deque[Dict[str, str]] = deque(maxlen=100)

    def send(self, title: str, message: str, level: str = "info") -> None:
        self.recent.appendleft({"title": title, "message": message, "level": level})
        log.info("NOTIFY [%s] %s: %s", level, title, message)
        if self.desktop and sys.platform == "darwin":
            try:
                safe = message.replace('"', "'")[:200]
                subprocess.run(["osascript", "-e", f'display notification "{safe}" with title "{title}" sound name "Glass"'],
                               check=False, timeout=5)
            except Exception:
                pass
        if self.token and self.chat:
            try:
                body = urllib.parse.urlencode({"chat_id": self.chat, "text": f"{title}\n{message}"}).encode()
                urllib.request.urlopen(f"https://api.telegram.org/bot{self.token}/sendMessage", body, timeout=8)
            except Exception as e:
                log.warning("telegram failed: %s", e)
