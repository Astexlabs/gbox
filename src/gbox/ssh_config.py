"""Safe, locked, atomic management of gbox-owned blocks in ~/.ssh/config."""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Iterator

from gbox.config import validate_box_name

SSH_CONFIG_PATH = Path.home() / ".ssh" / "config"
GBOX_KNOWN_HOSTS = Path.home() / ".ssh" / "gbox_known_hosts"

HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")
LIGHTNING_STUDIO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def _identity_file_line(identity_file: Path) -> str:
    text = str(identity_file)
    if any(ord(ch) < 32 or ord(ch) == 127 or ch == '"' for ch in text):
        raise ValueError(f"Unsafe SSH identity path: {text!r}")
    return f'  IdentityFile "{text}"'


def validate_hostname(hostname: str, *, required_suffix: str | None = None) -> str:
    """Strictly validate a DNS hostname before writing it into ~/.ssh/config."""
    cleaned = hostname.strip().rstrip(".")
    if not cleaned or len(cleaned) > 253 or not HOSTNAME_RE.match(cleaned):
        raise ValueError(f"Invalid or unsafe hostname: {hostname!r}")
    if required_suffix and not cleaned.lower().endswith(required_suffix.lower()):
        raise ValueError(f"Hostname {cleaned!r} does not end with expected suffix {required_suffix!r}")
    return cleaned


def _begin_marker(name: str) -> str:
    return f"# BEGIN gbox:{name}"


def _end_marker(name: str) -> str:
    return f"# END gbox:{name}"


def _block_pattern(name: str) -> re.Pattern[str]:
    escaped = re.escape(name)
    return re.compile(
        rf"\n?# BEGIN gbox:{escaped}\n.*?# END gbox:{escaped}\n?",
        re.DOTALL,
    )


@contextlib.contextmanager
def _ssh_config_lock(ssh_config_path: Path) -> Iterator[None]:
    lock_path = ssh_config_path.parent / ".gbox-ssh-config.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write_ssh_config(ssh_config_path: Path, content: str) -> None:
    """Atomically write SSH config, preserving symlinks and existing file permissions."""
    target = ssh_config_path.resolve() if ssh_config_path.is_symlink() else ssh_config_path
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = (target.stat().st_mode & 0o777) if target.exists() else 0o600

    tmp = target.with_name(f".{target.name}.gbox.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, target)
    except BaseException:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def clear_known_host(hostname: str, known_hosts: Path = GBOX_KNOWN_HOSTS) -> None:
    """Remove any stale host key entry for `hostname` from gbox's dedicated known_hosts."""
    if not hostname or not known_hosts.exists():
        return
    ssh_keygen = shutil.which("ssh-keygen")
    if not ssh_keygen:
        return
    try:
        subprocess.run(
            [ssh_keygen, "-R", hostname, "-f", str(known_hosts)],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def format_colab_ssh_block(
    name: str,
    colab_session: str,
    identity_file: Path,
    colab_bin: str | None = None,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
) -> str:
    """Build an ~/.ssh/config block for a Colab session using native ProxyCommand."""
    colab_path = colab_bin or shutil.which("colab") or str(Path.home() / ".local" / "bin" / "colab")
    proxy_cmd = (
        f"{shlex.quote(colab_path)} ssh --proxy-mode "
        f"-s {shlex.quote(colab_session)} -i {shlex.quote(str(identity_file))}"
    )
    lines = [
        _begin_marker(name),
        f"Host {name}",
        f"  HostName colab-{name}",
        "  User root",
        _identity_file_line(identity_file),
        "  IdentitiesOnly yes",
        f"  ProxyCommand {proxy_cmd}",
        "  StrictHostKeyChecking accept-new",
        f'  UserKnownHostsFile "{known_hosts}"',
        "  LogLevel ERROR",
        "  ServerAliveInterval 30",
        "  ServerAliveCountMax 6",
        "  Compression yes",
        _end_marker(name),
    ]
    return "\n".join(lines) + "\n"


def format_cloudflared_ssh_block(
    name: str,
    tunnel_hostname: str,
    identity_file: Path,
    cloudflared_bin: str | None = None,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
) -> str:
    """Build an ~/.ssh/config block for a box exposed via Cloudflare Quick Tunnel."""
    safe_host = validate_hostname(tunnel_hostname, required_suffix=".trycloudflare.com")
    cf_path = cloudflared_bin or shutil.which("cloudflared") or "/opt/homebrew/bin/cloudflared"
    proxy_cmd = f"{shlex.quote(cf_path)} access ssh --hostname %h"
    lines = [
        _begin_marker(name),
        f"Host {name}",
        f"  HostName {safe_host}",
        "  User root",
        _identity_file_line(identity_file),
        "  IdentitiesOnly yes",
        f"  ProxyCommand {proxy_cmd}",
        "  StrictHostKeyChecking accept-new",
        f'  UserKnownHostsFile "{known_hosts}"',
        "  LogLevel ERROR",
        "  ServerAliveInterval 30",
        "  ServerAliveCountMax 6",
        "  Compression yes",
        _end_marker(name),
    ]
    return "\n".join(lines) + "\n"


def format_tailscale_ssh_block(
    name: str,
    tailscale_hostname: str,
    identity_file: Path | None = None,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
) -> str:
    """Build an ~/.ssh/config block for a box reachable over Tailscale."""
    safe_host = validate_hostname(tailscale_hostname)
    lines = [
        _begin_marker(name),
        f"Host {name}",
        f"  HostName {safe_host}",
        "  User root",
    ]
    if identity_file is not None:
        lines.extend(
            [
                _identity_file_line(identity_file),
                "  IdentitiesOnly yes",
            ]
        )
    lines.extend(
        [
            "  StrictHostKeyChecking accept-new",
            f'  UserKnownHostsFile "{known_hosts}"',
            "  LogLevel ERROR",
            "  ServerAliveInterval 30",
            "  ServerAliveCountMax 6",
            "  Compression yes",
            _end_marker(name),
        ]
    )
    return "\n".join(lines) + "\n"


def format_lightning_ssh_block(
    name: str,
    studio_id: str,
    identity_file: Path | None = None,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
) -> str:
    """Build an ~/.ssh/config block for a Lightning AI Studio via ssh.lightning.ai."""
    validate_box_name(name)
    if not isinstance(studio_id, str) or not LIGHTNING_STUDIO_ID_RE.fullmatch(studio_id):
        raise ValueError(f"Invalid Lightning Studio ID: {studio_id!r}")
    key = identity_file or (Path.home() / ".ssh" / "lightning_ed25519")
    lines = [
        _begin_marker(name),
        f"Host {name}",
        "  HostName ssh.lightning.ai",
        f"  User s_{studio_id}",
        _identity_file_line(key),
        "  IdentitiesOnly yes",
        "  StrictHostKeyChecking accept-new",
        f'  UserKnownHostsFile "{known_hosts}"',
        "  LogLevel ERROR",
        "  ServerAliveInterval 30",
        "  ServerAliveCountMax 6",
        "  Compression yes",
        _end_marker(name),
    ]
    return "\n".join(lines) + "\n"


def upsert_ssh_block(name: str, block: str, ssh_config_path: Path = SSH_CONFIG_PATH) -> None:
    """Insert or replace the managed SSH config block for `name` atomically under a lock."""
    with _ssh_config_lock(ssh_config_path):
        existing = ssh_config_path.read_text(encoding="utf-8") if ssh_config_path.exists() else ""
        cleaned = _block_pattern(name).sub("\n", existing).rstrip()
        new_content = (cleaned + "\n\n" + block) if cleaned else block
        _atomic_write_ssh_config(ssh_config_path, new_content)


def remove_ssh_block(name: str, ssh_config_path: Path = SSH_CONFIG_PATH) -> bool:
    """Remove the managed SSH config block for `name`. Returns True if found and removed."""
    if not ssh_config_path.exists():
        return False
    with _ssh_config_lock(ssh_config_path):
        existing = ssh_config_path.read_text(encoding="utf-8")
        pattern = _block_pattern(name)
        if not pattern.search(existing):
            return False
        updated = pattern.sub("\n", existing)
        updated = re.sub(r"\n{3,}", "\n\n", updated).strip()
        if updated:
            updated += "\n"
        _atomic_write_ssh_config(ssh_config_path, updated)
        return True
