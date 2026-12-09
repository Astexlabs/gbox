"""Best-effort background update check and install for gbox itself."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from gbox.config import CONFIG_DIR

UPDATE_REPO_URL = os.environ.get("GBOX_UPDATE_REPO_URL", "git+https://github.com/Astexlabs/gbox.git")
RELEASES_URL = "https://api.github.com/repos/Astexlabs/gbox/releases/latest"
MAIN_VERSION_URL = "https://raw.githubusercontent.com/Astexlabs/gbox/main/src/gbox/__init__.py"
UPDATE_STATE_FILE = CONFIG_DIR / "update-state.json"
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
DISABLE_ENV = "GBOX_DISABLE_UPDATE_CHECK"

InstallRunner = Callable[[], "subprocess.CompletedProcess[str]"]


def _under_pytest() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ


def update_disabled() -> bool:
    return bool(os.environ.get(DISABLE_ENV)) or bool(os.environ.get("CI")) or _under_pytest()


def parse_version(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for part in version.strip().lstrip("vV").split("."):
        match = re.match(r"\d+", part)
        parts.append(int(match.group()) if match else 0)
    return tuple(parts)


def is_newer(latest: str, current: str) -> bool:
    latest_parts = parse_version(latest)
    current_parts = parse_version(current)
    width = max(len(latest_parts), len(current_parts))
    latest_parts += (0,) * (width - len(latest_parts))
    current_parts += (0,) * (width - len(current_parts))
    return latest_parts > current_parts


def read_state(state_file: Path = UPDATE_STATE_FILE) -> dict:
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(last_check: float, last_version: str | None, state_file: Path = UPDATE_STATE_FILE) -> None:
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_file.with_name(f".{state_file.name}.tmp.{os.getpid()}")
        tmp.write_text(
            json.dumps({"last_check": last_check, "last_version": last_version}, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(state_file)
    except OSError:
        pass


def should_check(now: float | None = None, state_file: Path = UPDATE_STATE_FILE) -> bool:
    if update_disabled():
        return False
    last = read_state(state_file).get("last_check")
    if not isinstance(last, (int, float)):
        return True
    return (time.time() if now is None else now) - float(last) >= CHECK_INTERVAL_SECONDS


def _fetch_json(url: str, timeout: float = 10.0) -> object:
    request = urllib.request.Request(url, headers={"User-Agent": "gbox-update-checker"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _fetch_text(url: str, timeout: float = 10.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "gbox-update-checker"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_latest_version(
    releases_url: str = RELEASES_URL, main_version_url: str = MAIN_VERSION_URL
) -> str | None:
    try:
        data = _fetch_json(releases_url)
        if isinstance(data, dict):
            tag = data.get("tag_name")
            if isinstance(tag, str) and tag.strip():
                return tag.strip().lstrip("vV")
    except Exception:
        pass
    try:
        text = _fetch_text(main_version_url)
    except Exception:
        return None
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else None


def default_install() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["uv", "tool", "install", "--force", UPDATE_REPO_URL],
        capture_output=True,
        text=True,
        timeout=300,
    )


def check_and_update(
    *,
    current_version: str,
    fetch_latest: Callable[[], str | None] = fetch_latest_version,
    run_install: InstallRunner = default_install,
    now: float | None = None,
    state_file: Path = UPDATE_STATE_FILE,
    on_update_start: Callable[[str], Callable[[bool, str | None], None]] | None = None,
) -> str:
    """Check once (throttled), install when newer. Returns current|updated|failed|unavailable|throttled."""
    checked_at = time.time() if now is None else now
    if not should_check(checked_at, state_file):
        return "throttled"
    try:
        latest = fetch_latest()
    except Exception:
        latest = None
    write_state(checked_at, latest, state_file)
    if latest is None:
        return "unavailable"
    if not is_newer(latest, current_version):
        return "current"
    stop = on_update_start(latest) if on_update_start is not None else (lambda _ok, _ver: None)
    try:
        result = run_install()
        ok = result.returncode == 0
    except Exception:
        stop(False, latest)
        return "failed"
    stop(ok, latest)
    return "updated" if ok else "failed"
