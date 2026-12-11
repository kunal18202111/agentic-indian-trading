"""News + sentiment. Google News RSS for headlines.
Sentiment: Claude if ANTHROPIC_API_KEY is set, else a simple keyword fallback.
News only nudges the score (-2..+2). It cannot create a trade on its own."""
import json
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from config import NEWS_MODEL

POS = ["surge", "beats", "record", "profit", "upgrade", "wins", "order", "growth",
       "buyback", "dividend", "rally", "strong"]
NEG = ["falls", "plunge", "miss", "loss", "downgrade", "fraud", "probe", "penalty",
       "default", "resigns", "weak", "ban", "raid", "lawsuit"]


def headlines(symbol: str, n=8):
    q = urllib.parse.quote(f"{symbol} share NSE")
    url = f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            root = ET.fromstring(r.read())
        return [i.findtext("title", "") for i in root.iter("item")][:n]
    except Exception:
        return []


def _keyword_score(titles):
    s = 0
    for t in titles:
        tl = t.lower()
        s += sum(w in tl for w in POS) - sum(w in tl for w in NEG)
    return max(-2, min(2, s)), "keyword match"


def _claude_score(symbol, titles):
    import anthropic
    client = anthropic.Anthropic()
    prompt = (
        f"Indian stock {symbol}. Headlines:\n- " + "\n- ".join(titles) +
        "\n\nRate the near-term impact on the stock price as an integer from -2 "
        "(very negative) to 2 (very positive); 0 if irrelevant or mixed. "
        'Reply only JSON: {"score": int, "reason": "max 15 words"}'
    )
    msg = client.messages.create(model=NEWS_MODEL, max_tokens=150,
                                 messages=[{"role": "user", "content": prompt}])
    data = json.loads(msg.content[0].text.strip())
    return max(-2, min(2, int(data["score"]))), data.get("reason", "")


def sentiment(symbol: str):
    titles = headlines(symbol)
    if not titles:
        return 0, "no news found", []
    try:
        if os.getenv("ANTHROPIC_API_KEY"):
            score, why = _claude_score(symbol, titles)
        else:
            score, why = _keyword_score(titles)
    except Exception:
        score, why = _keyword_score(titles)
    return score, why, titles
