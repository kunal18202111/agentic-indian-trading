"""Start backend (8000) and dashboard (3000) together. Ctrl-C stops both. Always boots in RESEARCH mode.
  python3 scripts/start.py"""
import signal, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    procs = [
        subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"], cwd=ROOT / "backend"),
        subprocess.Popen(["npm", "run", "start" if (ROOT / "frontend/.next").exists() else "dev"], cwd=ROOT / "frontend"),
    ]
    print("backend http://127.0.0.1:8000/docs   dashboard http://127.0.0.1:3000")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.send_signal(signal.SIGINT)
        for p in procs:
            try: p.wait(10)
            except Exception: p.kill()


if __name__ == "__main__":
    main()
