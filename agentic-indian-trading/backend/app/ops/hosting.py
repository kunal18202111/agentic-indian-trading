"""Step 6: where live orders may come from. Live trading is refused on a laptop / home connection: the host must declare itself a VPS
(DEPLOY_ENV=vps, set only in the systemd unit on the server) AND must not be macOS/Windows AND its public IP must equal the static IP
the owner registered (checked in ComplianceService). Unknown = refuse. This cannot prove the box is in Mumbai or that the IP is static;
those stay owner attestations."""
from __future__ import annotations

import os
import sys
from typing import Callable, Optional

from ..compliance.preflight import Check


def default_probe() -> dict:
    return {"deploy_env": os.environ.get("DEPLOY_ENV", ""), "platform": sys.platform}


def host_check(probe: Callable[[], dict] = default_probe) -> Check:
    p = probe()
    env, plat = (p.get("deploy_env") or "").lower(), (p.get("platform") or "").lower()
    if env != "vps":
        return Check("deployment_host", False, f"DEPLOY_ENV={env or 'unset'}: live orders are allowed only from the VPS (set DEPLOY_ENV=vps in its systemd unit)")
    if plat in ("darwin", "win32"):
        return Check("deployment_host", False, f"platform {plat} is a desktop OS, not the server")
    return Check("deployment_host", True, f"DEPLOY_ENV=vps on {plat}")
