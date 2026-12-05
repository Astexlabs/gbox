"""Integration with the local Superlogical Rex CLI and Rex.app."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

REX_APP_BINARY = Path(
    "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
)


class RexError(RuntimeError):
    """Raised when a Rex CLI command fails."""


def find_rex_binary() -> str | None:
    """Locate the local rex binary (PATH first, then inside Rex.app)."""
    found = shutil.which("rex")
    if found:
        return found
    if REX_APP_BINARY.exists():
        return str(REX_APP_BINARY)
    return None


def require_rex_binary() -> str:
    binary = find_rex_binary()
    if not binary:
        raise RexError(
            "Rex CLI not found on PATH or in /Applications/Rex.app. "
            "Install Rex.app or run `gbox doctor`."
        )
    return binary


def run_rex(
    args: list[str],
    *,
    check: bool = True,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    """Run a local rex CLI command and capture output."""
    try:
        binary = require_rex_binary()
        proc = subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RexError(f"Rex CLI timed out after {timeout:g}s.") from exc
    except OSError as exc:
        raise RexError(f"Could not run Rex CLI: {exc}") from exc
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip()
        raise RexError(f"rex {' '.join(args)} failed (exit {proc.returncode}): {msg}")
    return proc


def detect_tailnet_domain() -> str | None:
    """Extract the user's tailnet domain (e.g. 'taildc7bbd.ts.net') from `rex server status`."""
    binary = find_rex_binary()
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "server", "status"],
            capture_output=True,
            text=True,
            timeout=10.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None

    # Look for e.g. https://abdullahis-macbook-pro-rex.taildc7bbd.ts.net
    match = re.search(r"https://[a-zA-Z0-9-]+\.([a-zA-Z0-9-]+\.ts\.net)", proc.stdout)
    if match:
        return match.group(1)
    return None


def rex_version() -> str | None:
    """Return the first line of `rex version` if available."""
    binary = find_rex_binary()
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "version"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if proc.returncode == 0:
            return proc.stdout.strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def register_host(label: str, endpoints: list[str], *, icon: str | None = None) -> None:
    """Register (or replace) a remote host in Rex so it appears in Rex.app and `rex -S`."""
    if not endpoints:
        return
    # Remove any stale entry with the same label first (ignore if absent).
    run_rex(["hosts", "remove", label], check=False)
    cmd = ["hosts", "add", label, *endpoints]
    if icon:
        cmd.extend(["--icon", icon])
    run_rex(cmd, check=True)


def unregister_host(label: str) -> bool:
    """Remove a remote host from Rex. Returns True if removed."""
    if not find_rex_binary():
        return False
    try:
        proc = run_rex(["hosts", "remove", label], check=False)
    except RexError:
        return False
    return proc.returncode == 0


def check_hosts(
    labels: list[str] | None = None, timeout: float = 15.0
) -> dict[str, Any]:
    """Run `rex hosts check --json` and return parsed JSON (or empty dict on failure)."""
    if not find_rex_binary():
        return {}
    cmd = ["hosts", "check", "--json"]
    if labels:
        cmd.extend(labels)
    try:
        proc = run_rex(cmd, check=False, timeout=timeout)
    except RexError:
        return {}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}
