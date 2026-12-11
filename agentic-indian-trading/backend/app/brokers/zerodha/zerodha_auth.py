"""Official Kite Connect authentication only: the user logs in on Zerodha's own page, Zerodha redirects with a
request_token, and we exchange it for an access_token with the API secret. There is no automated/headless login here
and none should be added: Zerodha's terms prohibit bypassing its login. The access token expires daily (~06:00 IST)."""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from kiteconnect import KiteConnect

from ..base import SessionExpired

IST = ZoneInfo("Asia/Kolkata")
EXPIRY_HOUR = 6


def token_expiry(issued: datetime) -> datetime:
    issued = issued.astimezone(IST)
    exp = datetime.combine(issued.date(), time(EXPIRY_HOUR, 0), tzinfo=IST)
    if issued >= exp:
        exp += timedelta(days=1)
    return exp


class TokenStore:
    """Access token on disk with owner-only permissions (0600). Never logged, never in the database."""

    def __init__(self, directory: str):
        self.path = Path(directory) / "kite_token.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def save(self, access_token: str, user_id: str = "", now: Optional[datetime] = None) -> None:
        now = now or datetime.now(timezone.utc)
        self.path.write_text(json.dumps({"access_token": access_token, "user_id": user_id,
                                         "issued_at": now.isoformat()}))
        os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)

    def load(self, now: Optional[datetime] = None) -> Optional[str]:
        if not self.path.exists():
            return None
        d = json.loads(self.path.read_text())
        now = now or datetime.now(timezone.utc)
        if now >= token_expiry(datetime.fromisoformat(d["issued_at"])):
            return None
        return d["access_token"]

    def clear(self) -> None:
        if self.path.exists():
            self.path.unlink()


class ZerodhaAuth:
    def __init__(self, api_key: Optional[str], api_secret: Optional[str], store: TokenStore):
        self.api_key, self.api_secret, self.store = api_key, api_secret, store

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def login_url(self) -> str:
        if not self.api_key:
            raise SessionExpired("KITE_API_KEY is not set")
        return KiteConnect(api_key=self.api_key).login_url()

    def complete_login(self, request_token: str) -> dict:
        """Exchange the request_token (valid for minutes, single use) for an access token."""
        if not self.configured:
            raise SessionExpired("KITE_API_KEY / KITE_API_SECRET are not set")
        kite = KiteConnect(api_key=self.api_key)
        data = kite.generate_session(request_token, api_secret=self.api_secret)
        self.store.save(data["access_token"], data.get("user_id", ""))
        return {"user_id": data.get("user_id"), "user_name": data.get("user_name")}

    def access_token(self) -> Optional[str]:
        return self.store.load()
