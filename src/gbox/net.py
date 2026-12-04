"""Network helpers: DNS readiness (avoiding macOS NXDOMAIN caching), SSH probe, and HMAC-authenticated ntfy rendezvous."""

from __future__ import annotations

import hashlib
import hmac
import json
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any


def wait_for_dns(hostname: str, *, timeout: float = 30.0, extra_delay: float = 1.0) -> bool:
    """Wait until `hostname` resolves via public DNS (1.1.1.1) before touching macOS mDNSResponder.

    Querying macOS's local resolver before a fresh `*.trycloudflare.com` record finishes
    propagating causes mDNSResponder to negatively cache NXDOMAIN for minutes.
    Bails early if `dig @1.1.1.1` cannot reach UDP/53 (3 consecutive errors).
    """
    dig = shutil.which("dig")
    deadline = time.time() + timeout
    if not dig:
        time.sleep(4.0)
        return True

    consecutive_errors = 0
    while time.time() < deadline:
        try:
            proc = subprocess.run(
                [dig, "+short", "+time=2", "+tries=1", "@1.1.1.1", hostname],
                capture_output=True,
                text=True,
                timeout=4.0,
            )
            if proc.returncode != 0:
                consecutive_errors += 1
                if consecutive_errors >= 3:
                    return False
            else:
                consecutive_errors = 0
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                if lines:
                    if extra_delay > 0:
                        time.sleep(extra_delay)
                    return True
        except (OSError, subprocess.SubprocessError):
            consecutive_errors += 1
            if consecutive_errors >= 3:
                return False
        time.sleep(1.5)
    return False


def probe_ssh(
    host: str,
    *,
    retries: int = 5,
    delay: float = 2.0,
    overall_timeout: float = 45.0,
) -> tuple[bool, str]:
    """Verify SSH connectivity to `host` within an overall deadline. Returns (ok, last_error)."""
    if host.startswith("-"):
        return False, f"Unsafe host name: {host!r}"

    deadline = time.time() + overall_timeout
    last_err = ""
    for attempt in range(retries):
        remaining = deadline - time.time()
        if remaining <= 1.0:
            break
        per_call_timeout = min(12.0, remaining)
        try:
            proc = subprocess.run(
                ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", "--", host, "true"],
                capture_output=True,
                text=True,
                timeout=per_call_timeout,
            )
            if proc.returncode == 0:
                return True, ""
            last_err = (proc.stderr or proc.stdout or "").strip()
        except (OSError, subprocess.SubprocessError) as exc:
            last_err = str(exc)
        if attempt + 1 < retries and time.time() < deadline:
            time.sleep(min(delay * (1.5**attempt), 5.0))
    return False, last_err


def verify_hmac_payload(payload: dict[str, Any], secret: str) -> bool:
    """Verify the HMAC-SHA256 signature on an ntfy rendezvous payload."""
    sig = payload.get("sig")
    if not isinstance(sig, str) or not sig:
        return False
    body = {k: v for k, v in payload.items() if k != "sig"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def poll_ntfy_rendezvous(
    topic: str,
    *,
    hmac_secret: str | None = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """Poll an ephemeral ntfy.sh topic for a JSON readiness payload from a running Kaggle kernel."""
    url = f"https://ntfy.sh/{topic}/json?poll=1&since=all"
    req = urllib.request.Request(url, headers={"User-Agent": "gbox/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None

    latest: dict[str, Any] | None = None
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            outer = json.loads(line)
        except json.JSONDecodeError:
            continue
        if outer.get("event") != "message":
            continue
        msg = outer.get("message", "")
        try:
            payload = json.loads(msg)
            if not isinstance(payload, dict):
                continue
            if hmac_secret and not verify_hmac_payload(payload, hmac_secret):
                continue
            latest = payload
        except json.JSONDecodeError:
            continue
    return latest
