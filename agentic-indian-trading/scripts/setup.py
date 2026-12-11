"""One-time setup: Python 3.12 venv (via uv or python3.12), backend deps, frontend deps, .env from the template.
  python3 scripts/setup.py"""
import os, secrets, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(cmd, **kw):
    print("+", " ".join(map(str, cmd)))
    subprocess.check_call(cmd, **kw)


def main():
    py = shutil.which("python3.12") or shutil.which("python3.13")
    venv = ROOT / ".venv"
    if not venv.exists():
        if shutil.which("uv"):
            run(["uv", "venv", "--python", "3.12", str(venv)])
        elif py:
            run([py, "-m", "venv", str(venv)])
        else:
            sys.exit("Need Python 3.12+. Install uv (https://docs.astral.sh/uv/) or python3.12 and rerun.")
    req = str(ROOT / "backend/requirements.txt")
    if shutil.which("uv"):
        run(["uv", "pip", "install", "--python", str(venv / "bin/python"), "-r", req])
    else:
        run([str(venv / "bin/pip"), "install", "-r", req])
    if shutil.which("npm"):
        run(["npm", "install", "--no-audit", "--no-fund"], cwd=ROOT / "frontend")
    else:
        print("npm not found: install Node 20+ for the dashboard")
    env = ROOT / ".env"
    if not env.exists():
        text = (ROOT / ".env.example").read_text().replace("OWNER_PIN=choose-a-long-random-pin", f"OWNER_PIN={secrets.token_urlsafe(12)}")
        env.write_text(text); os.chmod(env, 0o600)
        print(f"created {env} with a random OWNER_PIN. Add your Kite keys there.")
    run([str(venv / "bin/alembic"), "upgrade", "head"], cwd=ROOT / "backend")
    print("\nSetup done. Next: make backend  |  make frontend  |  make test")


if __name__ == "__main__":
    main()
