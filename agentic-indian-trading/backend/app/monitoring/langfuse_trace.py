"""LLM tracing to Langfuse (self-hosted or cloud) over its public ingestion REST API: no SDK, so no version coupling.

Off unless LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set. Events are queued and sent by one background thread, so tracing can
never slow or break a trading cycle; if Langfuse is down the events are dropped (bounded queue) and a warning is logged once a minute.
What is sent: the prompt, the reply, model, latency, outcome. Never keys, PINs or broker data (the prompts contain only market features)."""
from __future__ import annotations

import base64
import json
import logging
import os
import queue
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

log = logging.getLogger("langfuse_trace")


class LangfuseTracer:
    def __init__(self, public_key: str = "", secret_key: str = "", host: str = "http://127.0.0.1:3002", post=None, flush_s: float = 2.0):
        self.pk, self.sk, self.host = public_key, secret_key, host.rstrip("/")
        self.enabled = bool(public_key and secret_key)
        self._post = post or self._http_post
        self._q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=500)
        self._flush_s = flush_s
        self._thread: Optional[threading.Thread] = None
        self.sent = 0
        self.dropped = 0
        self.last_error: Optional[str] = None
        self._warned = 0.0

    @classmethod
    def from_env(cls) -> "LangfuseTracer":
        return cls(os.getenv("LANGFUSE_PUBLIC_KEY", ""), os.getenv("LANGFUSE_SECRET_KEY", ""), os.getenv("LANGFUSE_HOST", "http://127.0.0.1:3002"))

    def configure(self, public_key: str, secret_key: str, host: str) -> None:
        """Called once at startup with values from Settings (.env is read by pydantic, not exported to os.environ)."""
        self.pk, self.sk, self.host = public_key or "", secret_key or "", (host or self.host).rstrip("/")
        self.enabled = bool(self.pk and self.sk)

    def _http_post(self, url: str, body: Dict[str, Any]) -> None:
        import httpx
        tok = base64.b64encode(f"{self.pk}:{self.sk}".encode()).decode()
        r = httpx.post(url, json=body, headers={"Authorization": f"Basic {tok}"}, timeout=10)
        r.raise_for_status()

    def generation(self, name: str, model: str, prompt: str, system: str, output: Optional[str], latency_s: float, outcome: str,
                   metadata: Optional[Dict[str, Any]] = None) -> None:
        """One LLM call = one trace holding one generation."""
        if not self.enabled:
            return
        now = datetime.now(timezone.utc)
        start = datetime.fromtimestamp(now.timestamp() - latency_s, timezone.utc)
        tid = str(uuid.uuid4())
        ts = now.isoformat()
        ev = [{"id": str(uuid.uuid4()), "type": "trace-create", "timestamp": ts,
               "body": {"id": tid, "name": name, "input": prompt, "output": output, "metadata": metadata or {}, "tags": ["trading", outcome]}},
              {"id": str(uuid.uuid4()), "type": "generation-create", "timestamp": ts,
               "body": {"id": str(uuid.uuid4()), "traceId": tid, "name": name, "model": model, "startTime": start.isoformat(), "endTime": ts,
                        "input": [{"role": "system", "content": system}, {"role": "user", "content": prompt}] if system else prompt,
                        "output": output, "level": "DEFAULT" if outcome == "ok" else "WARNING",
                        "statusMessage": None if outcome == "ok" else outcome, "metadata": {**(metadata or {}), "latency_s": round(latency_s, 3)}}}]
        for e in ev:
            try:
                self._q.put_nowait(e)
            except queue.Full:
                self.dropped += 1
        self._start()

    def _start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="langfuse", daemon=True)
        self._thread.start()

    def flush(self, timeout: float = 5.0) -> None:
        t0 = time.time()
        while not self._q.empty() and time.time() - t0 < timeout:
            time.sleep(0.05)

    def _run(self) -> None:
        while True:
            batch = []
            try:
                batch.append(self._q.get(timeout=self._flush_s * 5))
            except queue.Empty:
                return                                   # idle: thread exits, restarts on the next event
            time.sleep(self._flush_s)
            while len(batch) < 50:
                try:
                    batch.append(self._q.get_nowait())
                except queue.Empty:
                    break
            try:
                self._post(self.host + "/api/public/ingestion", {"batch": batch})
                self.sent += len(batch)
                self.last_error = None
            except Exception as e:
                self.dropped += len(batch)
                self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
                if time.time() - self._warned > 60:
                    self._warned = time.time()
                    log.warning("langfuse ingestion failed: %s", self.last_error)

    def status(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "host": self.host if self.enabled else None, "sent": self.sent, "dropped": self.dropped,
                "queued": self._q.qsize(), "error": self.last_error}


tracer = LangfuseTracer.from_env()
