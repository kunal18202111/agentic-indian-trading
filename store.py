"""SQLite store: signals, paper orders, hash-chained audit log. (Postgres later; same tables.)"""
import hashlib
import json
import sqlite3
from datetime import datetime

DB = "agent.db"


def _c():
    c = sqlite3.connect(DB)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, ts TEXT, symbol TEXT, action TEXT,
        strategy TEXT, data_ts TEXT, payload TEXT);
    CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, ts TEXT, mode TEXT, symbol TEXT, side TEXT,
        qty INTEGER, price REAL, status TEXT, idem TEXT UNIQUE, fees REAL);
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts TEXT, event TEXT, payload TEXT,
        prev TEXT, hash TEXT);""")
    return c


def audit(event, payload):
    c = _c()
    row = c.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    prev = row[0] if row else ""
    ts, body = datetime.now().isoformat(), json.dumps(payload, default=str, sort_keys=True)
    h = hashlib.sha256(f"{prev}{ts}{event}{body}".encode()).hexdigest()
    c.execute("INSERT INTO audit(ts,event,payload,prev,hash) VALUES(?,?,?,?,?)", (ts, event, body, prev, h))
    c.commit(); c.close()


def audit_ok():
    c = _c(); prev = ""
    for ts, ev, body, p, h in c.execute("SELECT ts,event,payload,prev,hash FROM audit ORDER BY id"):
        if p != prev or hashlib.sha256(f"{prev}{ts}{ev}{body}".encode()).hexdigest() != h:
            return False
        prev = h
    return True


def log_signal(symbol, sig, strategy="intraday-15m"):
    c = _c()
    c.execute("INSERT INTO signals(ts,symbol,action,strategy,data_ts,payload) VALUES(?,?,?,?,?,?)",
              (datetime.now().isoformat(), symbol, sig["action"], strategy, str(sig["time"]),
               json.dumps(sig, default=str)))
    c.commit(); c.close()
    if sig["action"] != "WAIT":
        audit("signal", {"symbol": symbol, **{k: sig[k] for k in ("action", "close", "score", "reasons", "plan")}})


def log_order(mode, symbol, side, qty, price, status, idem, fees=0.0):
    c = _c()
    try:
        c.execute("INSERT INTO orders(ts,mode,symbol,side,qty,price,status,idem,fees) VALUES(?,?,?,?,?,?,?,?,?)",
                  (datetime.now().isoformat(), mode, symbol, side, qty, price, status, idem, fees))
        c.commit()
    except sqlite3.IntegrityError:
        raise ValueError(f"duplicate order blocked: {idem}")
    finally:
        c.close()
    audit("order", dict(mode=mode, symbol=symbol, side=side, qty=qty, price=price, status=status, idem=idem))
