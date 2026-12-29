"""Best-effort background update check and install for gbox itself."""

from __future__ import annotations

import importlib.metadata
import json
import math
import os
import re
import subprocess
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from gbox.config import CONFIG_DIR, _atomic_write_json
from gbox.ssh_config import validate_hostname

DEFAULT_UPDATE_REPO_URL = "git+https://github.com/Astexlabs/gbox.git"
UPDATE_REPO_URL = os.environ.get("GBOX_UPDATE_REPO_URL", DEFAULT_UPDATE_REPO_URL)
RELEASES_URL = "https://api.github.com/repos/Astexlabs/gbox/releases/latest"
MAIN_COMMIT_URL = "https://api.github.com/repos/Astexlabs/gbox/commits/main"
MAIN_VERSION_URL = "https://raw.githubusercontent.com/Astexlabs/gbox/main/src/gbox/__init__.py"
UPDATE_STATE_FILE = CONFIG_DIR / "update-state.json"
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
DISABLE_ENV = "GBOX_DISABLE_UPDATE_CHECK"
_MAX_FETCH_BYTES = 1024 * 1024
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")

InstallRunner = Callable[[], "subprocess.CompletedProcess[str]"]


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        parsed = urllib.parse.urlsplit(resolved)
        if parsed.scheme != "https":
            raise urllib.error.URLError(f"Refusing non-HTTPS redirect to {parsed.scheme!r}.")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


_HTTPS_OPENER = urllib.request.build_opener(_HttpsOnlyRedirect())


def validate_update_repo_url(url: str) -> str:
    """Validate that the update repository URL uses HTTPS (git+https:// or https://)."""
    if not isinstance(url, str) or not url:
        raise ValueError("Update repo URL must be a non-empty string.")
    if (
        url.startswith("-")
        or not url.isascii()
        or any(ord(ch) <= 32 or ord(ch) == 127 or unicodedata.category(ch).startswith("C") for ch in url)
    ):
        raise ValueError(f"Unsafe update repo URL: {url!r}")
    if url.startswith("git+https://"):
        inner = url[len("git+") :]
        prefix = "git+"
    elif url.startswith("https://"):
        inner = url
        prefix = ""
    else:
        raise ValueError(f"Update repo URL must use git+https:// or https://: {url!r}")
    parsed = urllib.parse.urlsplit(inner)
    if parsed.scheme != "https" or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid update repo URL: {url!r}")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"Update repo URL must not contain credentials: {url!r}")
    if parsed.query or parsed.fragment:
        raise ValueError(f"Update repo URL must not contain query or fragment: {url!r}")
    if ":" in parsed.netloc:
        _, _, port_str = parsed.netloc.partition(":")
        if not port_str.isdigit() or port_str.startswith("0"):
            raise ValueError(f"Invalid port in update repo URL: {url!r}")
        port = int(port_str)
        if not (1 <= port <= 65535):
            raise ValueError(f"Invalid port in update repo URL: {url!r}")
    validate_hostname(parsed.hostname)
    if "\\" in parsed.path:
        raise ValueError(f"Invalid backslash in update repo URL: {url!r}")
    path_part, sep, ref = parsed.path.partition("@")
    if sep and (not _REF_RE.fullmatch(ref) or ".." in ref or "@" in ref or ref.endswith(".lock")):
        raise ValueError(f"Invalid git ref in update repo URL: {ref!r}")
    if sep:
        return f"{prefix}https://{parsed.netloc}{path_part}@{ref}"
    return f"{prefix}https://{parsed.netloc}{parsed.path}"


def _under_pytest() -> bool:
    return "PYTEST_CURRENT_TEST" in os.environ


def is_local_install() -> bool:
    """Return True when gbox was installed from a local path (file://) or editable checkout."""
    try:
        raw = importlib.metadata.distribution("gbox").read_text("direct_url.json")
    except Exception:
        return False
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    url = str(data.get("url") or "").strip().lower()
    if url.startswith("file://"):
        return True
    dir_info = data.get("dir_info")
    return isinstance(dir_info, dict) and bool(dir_info.get("editable"))


def update_disabled() -> bool:
    return (
        bool(os.environ.get(DISABLE_ENV))
        or bool(os.environ.get("CI"))
        or _under_pytest()
        or is_local_install()
    )


def parse_version(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for part in re.sub(r"^[vV]+", "", version.strip()).split(".")[:8]:
        match = re.match(r"\d{1,12}", part)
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
        _atomic_write_json(state_file, {"last_check": last_check, "last_version": last_version}, mode=0o600)
    except OSError:
        pass


def should_check(now: float | None = None, state_file: Path = UPDATE_STATE_FILE) -> bool:
    if update_disabled():
        return False
    last = read_state(state_file).get("last_check")
    if isinstance(last, bool) or not isinstance(last, (int, float)) or not math.isfinite(last):
        return True
    return (time.time() if now is None else now) - float(last) >= CHECK_INTERVAL_SECONDS


def _require_https_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"Refusing non-HTTPS URL: {url!r}")


def _fetch_bytes(url: str, timeout: float = 10.0) -> bytes:
    _require_https_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "gbox-update-checker"})
    with _HTTPS_OPENER.open(request, timeout=timeout) as response:
        raw = response.read(_MAX_FETCH_BYTES + 1)
        if len(raw) > _MAX_FETCH_BYTES:
            raise ValueError("Response exceeded size limit.")
        return raw


def _fetch_json(url: str, timeout: float = 10.0) -> object:
    return json.loads(_fetch_bytes(url, timeout=timeout).decode("utf-8"))


def _fetch_text(url: str, timeout: float = 10.0) -> str:
    return _fetch_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def _fetch_main_commit_sha(commit_url: str = MAIN_COMMIT_URL) -> str | None:
    try:
        data = _fetch_json(commit_url)
    except Exception:
        return None
    if isinstance(data, dict):
        sha = data.get("sha")
        if isinstance(sha, str) and _SHA_RE.fullmatch(sha):
            return sha
    return None


def fetch_latest_ref(
    releases_url: str = RELEASES_URL,
    main_version_url: str = MAIN_VERSION_URL,
    main_commit_url: str = MAIN_COMMIT_URL,
) -> tuple[str, str] | None:
    """Return (version, git_ref) pinned to a release tag or commit SHA; None if unpinnable."""
    try:
        data = _fetch_json(releases_url)
        if isinstance(data, dict):
            tag = data.get("tag_name")
            if isinstance(tag, str):
                cleaned_tag = tag.strip()
                ver = cleaned_tag[1:] if cleaned_tag[:1] in ("v", "V") else cleaned_tag
                if _VERSION_RE.fullmatch(ver) and _REF_RE.fullmatch(cleaned_tag) and ".." not in cleaned_tag:
                    return ver, cleaned_tag
    except Exception:
        pass
    try:
        text = _fetch_text(main_version_url)
    except Exception:
        return None
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not match:
        return None
    ver = match.group(1).strip()
    if not _VERSION_RE.fullmatch(ver):
        return None
    sha = _fetch_main_commit_sha(main_commit_url)
    if not sha:
        return None
    return ver, sha


def fetch_latest_version(
    releases_url: str = RELEASES_URL, main_version_url: str = MAIN_VERSION_URL
) -> str | None:
    found = fetch_latest_ref(releases_url=releases_url, main_version_url=main_version_url)
    return found[0] if found else None


def build_install_target(repo_url: str = UPDATE_REPO_URL, ref: str | None = None) -> str:
    safe_url = validate_update_repo_url(repo_url)
    if not ref:
        return safe_url
    if not _REF_RE.fullmatch(ref) or ".." in ref or ref.endswith(".lock"):
        raise ValueError(f"Invalid git ref: {ref!r}")
    # Preserve any explicit @ref already supplied by the user.
    prefix = "git+" if safe_url.startswith("git+") else ""
    inner = safe_url[len(prefix) :]
    if "@" in urllib.parse.urlsplit(inner).path:
        return safe_url
    return f"git+{inner}@{ref}"


def default_install(ref: str | None = None) -> subprocess.CompletedProcess[str]:
    target = build_install_target(UPDATE_REPO_URL, ref=ref)
    return subprocess.run(
        ["uv", "tool", "install", "--force", target],
        capture_output=True,
        text=True,
        cwd="/",
        timeout=300,
    )


def check_and_update(
    *,
    current_version: str,
    fetch_latest: Callable[[], str | None] = fetch_latest_version,
    run_install: InstallRunner | None = None,
    now: float | None = None,
    state_file: Path = UPDATE_STATE_FILE,
    on_update_start: Callable[[str], Callable[[bool, str | None], None]] | None = None,
) -> str:
    """Check once (throttled), install when newer. Returns current|updated|failed|unavailable|throttled."""
    checked_at = time.time() if now is None else now
    if not should_check(checked_at, state_file):
        return "throttled"
    ref: str | None = None
    try:
        if fetch_latest is fetch_latest_version:
            found = fetch_latest_ref()
            if found is None:
                latest = None
            else:
                latest, ref = found
        else:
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
        if run_install is None:
            result = default_install(ref=ref)
        else:
            result = run_install()
        ok = result.returncode == 0
    except Exception:
        stop(False, latest)
        return "failed"
    stop(ok, latest)
    return "updated" if ok else "failed"
