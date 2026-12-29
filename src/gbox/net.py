"""Network helpers: DNS readiness (avoiding macOS NXDOMAIN caching), SSH probe, and HMAC-authenticated ntfy rendezvous."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

from gbox.ssh_config import validate_hostname

_NTFY_TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_NTFY_BYTES = 2 * 1024 * 1024


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("Refusing redirect on rendezvous poll.")


_NTFY_OPENER = urllib.request.build_opener(_RejectRedirects())


def wait_for_dns(hostname: str, *, timeout: float = 30.0, extra_delay: float = 1.0) -> bool:
    """Wait until `hostname` resolves via public DNS (1.1.1.1) before touching macOS mDNSResponder.

    Querying macOS's local resolver before a fresh `*.trycloudflare.com` record finishes
    propagating causes mDNSResponder to negatively cache NXDOMAIN for minutes.
    Bails early if `dig @1.1.1.1` cannot reach UDP/53 (3 consecutive errors).
    """
    safe_host = validate_hostname(hostname)
    dig = shutil.which("dig")
    deadline = time.time() + timeout
    if not dig:
        time.sleep(4.0)
        return True

    consecutive_errors = 0
    while time.time() < deadline:
        try:
            proc = subprocess.run(
                [dig, "+short", "+time=2", "+tries=1", "@1.1.1.1", safe_host],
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
    fail_fast_on_auth: bool = False,
) -> tuple[bool, str]:
    """Verify SSH connectivity to `host` within an overall deadline. Returns (ok, last_error)."""
    if not host or host.lstrip().startswith("-") or any(ord(ch) <= 32 or 127 <= ord(ch) <= 0x9F for ch in host):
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
            if fail_fast_on_auth and "permission denied (publickey)" in last_err.lower():
                return False, last_err
        except (OSError, subprocess.SubprocessError) as exc:
            last_err = str(exc)
        if attempt + 1 < retries and time.time() < deadline:
            time.sleep(min(delay * (1.5**attempt), 5.0))
    return False, last_err


def verify_hmac_payload(payload: dict[str, Any], secret: str) -> bool:
    """Verify the HMAC-SHA256 signature on an ntfy rendezvous payload."""
    if not isinstance(secret, str) or not secret:
        return False
    sig = payload.get("sig")
    if not isinstance(sig, str) or not _HEX_SHA256_RE.fullmatch(sig):
        return False
    body = {k: v for k, v in payload.items() if k != "sig"}
    try:
        canonical = json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return False
    expected = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def poll_ntfy_rendezvous(
    topic: str,
    *,
    hmac_secret: str | None = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """Poll an ephemeral ntfy.sh topic for a JSON readiness payload from a running Kaggle kernel."""
    if not isinstance(topic, str) or not _NTFY_TOPIC_RE.fullmatch(topic):
        raise ValueError(f"Invalid ntfy topic: {topic!r}")
    url = f"https://ntfy.sh/{topic}/json?poll=1&since=all"
    req = urllib.request.Request(url, headers={"User-Agent": "gbox/0.1"})
    latest: dict[str, Any] | None = None
    try:
        with _NTFY_OPENER.open(req, timeout=timeout) as resp:
            total = 0
            while total < _MAX_NTFY_BYTES:
                raw_line = resp.readline(_MAX_NTFY_BYTES - total + 1)
                if not raw_line:
                    break
                total += len(raw_line)
                if total > _MAX_NTFY_BYTES:
                    break
                line = raw_line.decode("utf-8", errors="ignore").strip()
                if not line:
                    continue
                try:
                    outer = json.loads(line)
                except (json.JSONDecodeError, ValueError, RecursionError):
                    continue
                if not isinstance(outer, dict) or outer.get("event") != "message":
                    continue
                msg = outer.get("message", "")
                if not isinstance(msg, str):
                    continue
                try:
                    payload = json.loads(msg)
                    if not isinstance(payload, dict):
                        continue
                    if hmac_secret is not None and not verify_hmac_payload(payload, hmac_secret):
                        continue
                    latest = payload
                except (json.JSONDecodeError, ValueError, RecursionError):
                    continue
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
        return latest
    return latest
