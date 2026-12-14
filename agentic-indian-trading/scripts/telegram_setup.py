"""Connect your phone in 2 minutes.
1. In Telegram, open @BotFather -> /newbot -> copy the token it gives you.
2. Open your new bot in Telegram and send it any message (e.g. "hi").
3. Run:  python3 scripts/telegram_setup.py <TOKEN>
   It finds your chat id, writes TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID into .env and sends a test message.
Restart the backend afterwards (or let tomorrow's autopilot start do it)."""
import json
import pathlib
import re
import sys
import urllib.parse
import urllib.request

ENV = pathlib.Path(__file__).resolve().parents[1] / ".env"


def call(token: str, method: str, **params) -> dict:
    data = urllib.parse.urlencode(params).encode() if params else None
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}", data, timeout=15) as r:
        return json.loads(r.read().decode())


def set_env(key: str, value: str) -> None:
    text = ENV.read_text() if ENV.exists() else ""
    lines = [ln for ln in text.splitlines() if not re.match(rf"^{key}=", ln)]      # drop every old copy (the .env had duplicates)
    lines.append(f"{key}={value}")
    ENV.write_text("\n".join(lines) + "\n")


def main() -> int:
    token = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    if not token:
        print(__doc__); return 2
    me = call(token, "getMe")
    if not me.get("ok"):
        print("Token rejected by Telegram:", me); return 1
    ups = call(token, "getUpdates").get("result", [])
    chats = {}
    for u in ups:
        c = (u.get("message") or {}).get("chat") or {}
        if c.get("type") == "private":
            chats[str(c["id"])] = c.get("first_name", "") + " " + c.get("last_name", "")
    if not chats:
        print(f"No message found. Open https://t.me/{me['result']['username']} , send 'hi', then run this again."); return 1
    if len(chats) > 1:
        print("More than one person messaged the bot:", chats, "- using the most recent one. Edit TELEGRAM_CHAT_ID in .env if wrong.")
    chat_id = list(chats)[-1]
    set_env("TELEGRAM_BOT_TOKEN", token)
    set_env("TELEGRAM_CHAT_ID", chat_id)
    call(token, "sendMessage", chat_id=chat_id, text="Trading bot connected. After the backend restarts, send /help.")
    print(f"Saved chat id {chat_id} ({chats[chat_id].strip()}) to .env and sent a test message. Restart the backend to enable commands.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
