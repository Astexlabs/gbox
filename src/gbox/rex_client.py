"""Integration with the local Superlogical Rex CLI and Rex.app."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any

from gbox.config import validate_box_name
from gbox.ssh_config import validate_hostname

REX_APP_BINARY = Path(
    "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
)


class RexError(RuntimeError):
    """Raised when a Rex CLI command fails."""


def validate_rex_endpoint(endpoint: str, *, required_suffix: str | None = None) -> str:
    """Validate a Rex endpoint (`ssh://<box-name>` or `https://<hostname>[:port]`)."""
    if not isinstance(endpoint, str) or not endpoint:
        raise ValueError("Rex endpoint must be a non-empty string.")
    if not endpoint.isascii() or any(ord(ch) <= 32 or ord(ch) == 127 or ch == "\\" for ch in endpoint):
        raise ValueError(f"Unsafe Rex endpoint: {endpoint!r}")
    if endpoint.lower().startswith("ssh://"):
        if required_suffix:
            raise ValueError(f"Expected https:// Rex endpoint, got: {endpoint!r}")
        host = endpoint[len("ssh://") :]
        if any(ch in host for ch in ("@", "/", "?", "#", ":")) or ".." in host:
            raise ValueError(f"Invalid ssh:// Rex endpoint: {endpoint!r}")
        safe_host = validate_hostname(host)
        return f"ssh://{safe_host}"
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"Unsupported Rex endpoint scheme: {endpoint!r}")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"Rex endpoint must not include userinfo: {endpoint!r}")
    if "?" in endpoint or "#" in endpoint:
        raise ValueError(f"Rex endpoint must not include query or fragment: {endpoint!r}")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError(f"Rex endpoint must not include path, query, or fragment: {endpoint!r}")
    if not parsed.hostname or ".." in parsed.hostname:
        raise ValueError(f"Missing or invalid hostname in Rex endpoint: {endpoint!r}")
    safe_host = validate_hostname(parsed.hostname, required_suffix=required_suffix)
    host_port = parsed.netloc
    if ":" in host_port:
        _, _, port_str = host_port.partition(":")
        if not port_str.isdigit() or port_str.startswith("0"):
            raise ValueError(f"Invalid port in Rex endpoint: {endpoint!r}")
        port = int(port_str)
        if not (1 <= port <= 65535):
            raise ValueError(f"Invalid port in Rex endpoint: {endpoint!r}")
        return f"https://{safe_host}:{port}"
    return f"https://{safe_host}"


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
    safe_label = validate_box_name(label)
    safe_endpoints = [validate_rex_endpoint(ep) for ep in endpoints]
    if icon is not None and (
        not icon or icon.lstrip().startswith("-") or any(ord(ch) < 32 or 127 <= ord(ch) <= 0x9F for ch in icon)
    ):
        raise ValueError(f"Invalid Rex icon: {icon!r}")
    # Remove any stale entry with the same label first (ignore if absent).
    run_rex(["hosts", "remove", safe_label], check=False)
    cmd = ["hosts", "add", safe_label, *safe_endpoints]
    if icon:
        cmd.extend(["--icon", icon])
    run_rex(cmd, check=True)


def _safe_rex_label(label: str) -> str:
    if (
        not isinstance(label, str)
        or not label
        or label.startswith("-")
        or any(ord(ch) < 32 or 127 <= ord(ch) <= 0x9F for ch in label)
    ):
        raise ValueError(f"Invalid Rex label: {label!r}")
    return label


def unregister_host(label: str) -> bool:
    """Remove a remote host from Rex. Returns True if removed."""
    if not find_rex_binary():
        return False
    try:
        safe_label = _safe_rex_label(label)
        proc = run_rex(["hosts", "remove", safe_label], check=False)
    except (RexError, ValueError):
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
        try:
            cmd.extend(_safe_rex_label(label) for label in labels)
        except ValueError:
            return {}
    try:
        proc = run_rex(cmd, check=False, timeout=timeout)
    except RexError:
        return {}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        return json.loads(proc.stdout)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return {}
