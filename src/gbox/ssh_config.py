"""Safe, locked, atomic management of gbox-owned blocks in ~/.ssh/config."""

from __future__ import annotations

import base64
import binascii
import contextlib
import fcntl
import os
import re
import secrets
import shlex
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Iterator

from gbox.config import _atomic_write, validate_box_name

SSH_CONFIG_PATH = Path.home() / ".ssh" / "config"
GBOX_KNOWN_HOSTS = Path.home() / ".ssh" / "gbox_known_hosts"

HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")
LIGHTNING_STUDIO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
ALLOWED_HOST_KEY_TYPES = frozenset({
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "ssh-rsa",
})
_ECDSA_CURVES: dict[str, tuple[bytes, int, int, int]] = {
    "ecdsa-sha2-nistp256": (
        b"nistp256",
        65,
        0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF,
        0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B,
    ),
    "ecdsa-sha2-nistp384": (
        b"nistp384",
        97,
        0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFFFF0000000000000000FFFFFFFF,
        0xB3312FA7E23EE7E4988E056BE3F82D19181D9C6EFE8141120314088F5013875AC656398D8A2ED19D2A85C8EDD3EC2AEF,
    ),
    "ecdsa-sha2-nistp521": (
        b"nistp521",
        133,
        0x01FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF,
        0x0051953EB9618E1C9A1F929A21A0B68540EEA2DA725B99B315F3B8B489918EF109E156193951EC7E937B1652C0BD3BB1BF073573DF883D2C34F1EF451FD46B503F00,
    ),
}
_ED25519_P = (1 << 255) - 19
_ED25519_D = (-121665 * pow(121666, _ED25519_P - 2, _ED25519_P)) % _ED25519_P
_BASE64_KEY_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_FIRST_SCOPE_RE = re.compile(r"(?im)^[ \t]*(?:host|match)(?:[ \t]+|=)")


def _has_unsafe_ctrl(text: str) -> bool:
    return any(ord(ch) < 32 or 127 <= ord(ch) <= 0x9F for ch in text)


def _escape_ssh_percent(value: str) -> str:
    return value.replace("%", "%%")


def _quoted_ssh_path_line(directive: str, path: Path) -> str:
    text = str(path)
    if _has_unsafe_ctrl(text) or any(ch in ('"', "\\") for ch in text) or "${" in text:
        raise ValueError(f"Unsafe SSH path for {directive}: {text!r}")
    return f'  {directive} "{_escape_ssh_percent(text)}"'


def _identity_file_line(identity_file: Path) -> str:
    return _quoted_ssh_path_line("IdentityFile", identity_file)


def _safe_proxy_arg(value: str, label: str) -> str:
    if _has_unsafe_ctrl(value):
        raise ValueError(f"Unsafe ProxyCommand {label}: {value!r}")
    return _escape_ssh_percent(shlex.quote(value))


def _read_ssh_string(blob: bytes, offset: int) -> tuple[bytes, int]:
    if offset + 4 > len(blob):
        raise ValueError("Truncated SSH key field length.")
    length = struct.unpack(">I", blob[offset : offset + 4])[0]
    offset += 4
    if offset + length > len(blob):
        raise ValueError("Truncated SSH key field data.")
    return blob[offset : offset + length], offset + length


def _validate_mpint(raw: bytes, label: str) -> int:
    if not raw:
        raise ValueError(f"Empty {label} mpint in SSH key.")
    if raw[0] & 0x80:
        raise ValueError(f"Negative {label} mpint in SSH key.")
    if len(raw) >= 2 and raw[0] == 0x00 and not (raw[1] & 0x80):
        raise ValueError(f"Non-minimal {label} mpint in SSH key.")
    if len(raw) == 1 and raw[0] == 0x00:
        raise ValueError(f"Zero {label} mpint in SSH key.")
    return int.from_bytes(raw, "big")


def _validate_ssh_key_wire(key_type: str, blob: bytes) -> None:
    wire_type_bytes, offset = _read_ssh_string(blob, 0)
    wire_type = wire_type_bytes.decode("ascii", errors="replace")
    if wire_type != key_type:
        raise ValueError(f"SSH host key type mismatch: header {wire_type!r} != {key_type!r}")
    if key_type == "ssh-ed25519":
        pub, offset = _read_ssh_string(blob, offset)
        if len(pub) != 32 or offset != len(blob):
            raise ValueError("Malformed ssh-ed25519 public key.")
        y = int.from_bytes(pub, "little") & ((1 << 255) - 1)
        if y <= 1 or y >= _ED25519_P - 1:
            raise ValueError("Invalid ssh-ed25519 public key point.")
        y2 = (y * y) % _ED25519_P
        u = (y2 - 1) % _ED25519_P
        v = (_ED25519_D * y2 + 1) % _ED25519_P
        x2 = (u * pow(v, _ED25519_P - 2, _ED25519_P)) % _ED25519_P
        if x2 == 0 or pow(x2, (_ED25519_P - 1) // 2, _ED25519_P) != 1:
            raise ValueError("Off-curve ssh-ed25519 public key point.")
    elif key_type in _ECDSA_CURVES:
        expected_curve, expected_point_len, prime, b_coeff = _ECDSA_CURVES[key_type]
        curve, offset = _read_ssh_string(blob, offset)
        point, offset = _read_ssh_string(blob, offset)
        if (
            curve != expected_curve
            or len(point) != expected_point_len
            or point[0] != 0x04
            or offset != len(blob)
        ):
            raise ValueError(f"Malformed {key_type} public key.")
        coord_len = (expected_point_len - 1) // 2
        x = int.from_bytes(point[1 : 1 + coord_len], "big")
        y = int.from_bytes(point[1 + coord_len :], "big")
        if not (0 <= x < prime and 0 <= y < prime):
            raise ValueError(f"Out-of-range {key_type} public key coordinates.")
        if (y * y) % prime != (x * x * x - 3 * x + b_coeff) % prime:
            raise ValueError(f"Off-curve {key_type} public key point.")
    elif key_type == "ssh-rsa":
        e_bytes, offset = _read_ssh_string(blob, offset)
        n_bytes, offset = _read_ssh_string(blob, offset)
        if offset != len(blob) or not e_bytes or not n_bytes:
            raise ValueError("Malformed ssh-rsa public key.")
        e_val = _validate_mpint(e_bytes, "exponent")
        n_val = _validate_mpint(n_bytes, "modulus")
        if e_val < 3 or e_val % 2 == 0 or e_val >= n_val or e_val.bit_length() > 64:
            raise ValueError("Invalid ssh-rsa public exponent.")
        if n_val <= 0 or n_val % 2 == 0 or n_val.bit_length() < 2048:
            raise ValueError("Weak or invalid ssh-rsa public key.")
    else:
        raise ValueError(f"Unsupported SSH host key type: {key_type!r}")


def validate_ssh_host_key(key_line: str) -> str:
    """Validate an OpenSSH host public key line and return '<type> <base64>' without comment."""
    if not isinstance(key_line, str):
        raise ValueError("SSH host key must be a string.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key_line):
        raise ValueError("SSH host key contains control characters.")
    parts = key_line.strip().split()
    if len(parts) < 2:
        raise ValueError("SSH host key must contain key type and base64 data.")
    key_type, key_b64 = parts[0], parts[1]
    if key_type not in ALLOWED_HOST_KEY_TYPES:
        raise ValueError(f"Unsupported SSH host key type: {key_type!r}")
    if not _BASE64_KEY_RE.fullmatch(key_b64) or len(key_b64) % 4 != 0:
        raise ValueError("Invalid base64 encoding in SSH host key.")
    try:
        blob = base64.b64decode(key_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 encoding in SSH host key.") from exc
    if base64.b64encode(blob).decode("ascii") != key_b64:
        raise ValueError("Non-canonical base64 encoding in SSH host key.")
    if not (32 <= len(blob) <= 8192):
        raise ValueError("SSH host key length out of bounds.")
    _validate_ssh_key_wire(key_type, blob)
    return f"{key_type} {key_b64}"


def validate_hostname(hostname: str, *, required_suffix: str | None = None) -> str:
    """Strictly validate a DNS hostname before writing it into ~/.ssh/config."""
    if not isinstance(hostname, str) or not hostname.isascii() or _has_unsafe_ctrl(hostname):
        raise ValueError(f"Invalid or unsafe hostname: {hostname!r}")
    stripped = hostname.strip(" ")
    if stripped.endswith(".."):
        raise ValueError(f"Invalid or unsafe hostname: {hostname!r}")
    cleaned = stripped.removesuffix(".")
    if not cleaned or len(cleaned) > 253 or not HOSTNAME_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid or unsafe hostname: {hostname!r}")
    if required_suffix:
        suffix_lower = required_suffix.lower().lstrip(".")
        cleaned_lower = cleaned.lower()
        if required_suffix.startswith("."):
            ok = cleaned_lower.endswith("." + suffix_lower)
        else:
            ok = cleaned_lower == suffix_lower or cleaned_lower.endswith("." + suffix_lower)
        if not ok:
            raise ValueError(f"Hostname {cleaned!r} does not end with expected suffix {required_suffix!r}")
    return cleaned


def _begin_marker(name: str) -> str:
    return f"# BEGIN gbox:{name}"


def _end_marker(name: str) -> str:
    return f"# END gbox:{name}"


def _block_pattern(name: str) -> re.Pattern[str]:
    escaped = re.escape(name)
    return re.compile(
        rf"(?ms)^# BEGIN gbox:{escaped}\r?\n.*?^# END gbox:{escaped}(?:\r?\n|\Z)",
    )


@contextlib.contextmanager
def _ssh_config_lock(ssh_config_path: Path) -> Iterator[None]:
    target = ssh_config_path.resolve() if ssh_config_path.is_symlink() else ssh_config_path
    lock_path = target.parent / ".gbox-ssh-config.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | _O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write_ssh_config(ssh_config_path: Path, content: str) -> None:
    """Atomically write SSH config, preserving existing file permissions."""
    target = ssh_config_path
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = target.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o600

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


@contextlib.contextmanager
def _known_hosts_lock(known_hosts: Path) -> Iterator[None]:
    target = known_hosts.resolve() if known_hosts.is_symlink() else known_hosts
    lock_path = target.parent / ".gbox-known-hosts.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | _O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _glob_match(pattern: str, text: str) -> bool:
    """Linear-backtracking-free glob match supporting only '*' and '?'."""
    pi = ti = 0
    star_idx = -1
    match_idx = 0
    plen, tlen = len(pattern), len(text)
    while ti < tlen:
        if pi < plen and (pattern[pi] == text[ti] or pattern[pi] == "?"):
            pi += 1
            ti += 1
        elif pi < plen and pattern[pi] == "*":
            star_idx = pi
            match_idx = ti
            pi += 1
        elif star_idx != -1:
            pi = star_idx + 1
            match_idx += 1
            ti = match_idx
        else:
            return False
    while pi < plen and pattern[pi] == "*":
        pi += 1
    return pi == plen


def _pattern_matches_host(pattern: str, target_lower: str) -> bool:
    pat = pattern.strip().lower().rstrip(".")
    if pat.startswith("[") and "]:" in pat:
        pat = pat[1:].split("]:", 1)[0].rstrip(".")
    elif pat.count(":") == 1:
        host_only, port_part = pat.rsplit(":", 1)
        if port_part.isdigit():
            pat = host_only.rstrip(".")
    if not pat:
        return False
    if pat == target_lower:
        return True
    if "*" in pat or "?" in pat:
        return _glob_match(pat, target_lower)
    return False


def _known_hosts_line_matches(line: str, target_host: str) -> bool:
    """Return True if a non-marker known_hosts line matches `target_host` (honoring `!` negation)."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return False
    parts = stripped.split()
    if not parts or parts[0] in ("@cert-authority", "@revoked"):
        return False
    target_lower = target_host.lower().rstrip(".")
    matched = False
    for raw_pattern in parts[0].split(","):
        pat = raw_pattern.strip()
        if not pat:
            continue
        if pat.startswith("!"):
            if _pattern_matches_host(pat[1:], target_lower):
                return False
        elif _pattern_matches_host(pat, target_lower):
            matched = True
    return matched


def _clear_known_host_unlocked(hostname: str, known_hosts: Path, *, strict: bool = False) -> bool:
    if not hostname or not known_hosts.exists():
        return True
    if hostname.lstrip().startswith("-") or _has_unsafe_ctrl(hostname):
        return False
    ssh_keygen = shutil.which("ssh-keygen")
    if not ssh_keygen:
        if strict:
            raise RuntimeError("`ssh-keygen` not found; cannot safely clear hashed known_hosts entries.")
        return False
    try:
        proc = subprocess.run(
            [ssh_keygen, "-R", hostname, "-f", str(known_hosts)],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if proc.returncode != 0 and strict:
            raise RuntimeError(f"Failed to clear stale known_hosts entry for {hostname!r}.")
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        if strict:
            raise RuntimeError(f"Failed to clear stale known_hosts entry for {hostname!r}: {exc}") from exc
        return False


def clear_known_host(hostname: str, known_hosts: Path = GBOX_KNOWN_HOSTS) -> None:
    """Remove any stale host key entry for `hostname` from gbox's dedicated known_hosts."""
    if not hostname:
        return
    target = known_hosts.resolve() if known_hosts.is_symlink() else known_hosts
    with _known_hosts_lock(target):
        if target.exists():
            _clear_known_host_unlocked(hostname, target)


def pin_known_host(
    hostname: str,
    host_key: str,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
) -> None:
    """Atomically replace any entry for `hostname` with a validated pinned host key placed first."""
    safe_host = validate_hostname(hostname).lower()
    safe_key = validate_ssh_host_key(host_key)
    target = known_hosts.resolve() if known_hosts.is_symlink() else known_hosts
    with _known_hosts_lock(target):
        has_hashed = False
        if target.exists():
            raw_existing = target.read_bytes().decode("utf-8", errors="replace")
            has_hashed = any(ln.lstrip().startswith("|1|") for ln in raw_existing.splitlines())
        _clear_known_host_unlocked(safe_host, target, strict=has_hashed)
        existing = target.read_bytes().decode("utf-8", errors="replace") if target.exists() else ""
        kept: list[str] = []
        for line in existing.splitlines():
            if not line.strip():
                continue
            if _known_hosts_line_matches(line, safe_host):
                continue
            kept.append(line)
        ordered = [f"{safe_host} {safe_key}", *kept]
        content = ("\n".join(ordered) + "\n").encode("utf-8")
        _atomic_write(target, content, mode=0o600)


def format_colab_ssh_block(
    name: str,
    colab_session: str,
    identity_file: Path,
    colab_bin: str | None = None,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
) -> str:
    """Build an ~/.ssh/config block for a Colab session using native ProxyCommand."""
    safe_name = validate_box_name(name)
    safe_session = validate_box_name(colab_session)
    colab_path = colab_bin or shutil.which("colab") or str(Path.home() / ".local" / "bin" / "colab")
    proxy_cmd = (
        f"{_safe_proxy_arg(colab_path, 'binary')} ssh --proxy-mode "
        f"-s {_safe_proxy_arg(safe_session, 'session')} -i {_safe_proxy_arg(str(identity_file), 'identity')}"
    )
    lines = [
        _begin_marker(safe_name),
        f"Host {safe_name}",
        f"  HostName colab-{safe_name}",
        "  User root",
        _identity_file_line(identity_file),
        "  IdentitiesOnly yes",
        f"  ProxyCommand {proxy_cmd}",
        "  StrictHostKeyChecking accept-new",
        _quoted_ssh_path_line("UserKnownHostsFile", known_hosts),
        "  LogLevel ERROR",
        "  ConnectTimeout 15",
        "  TCPKeepAlive yes",
        "  ServerAliveInterval 30",
        "  ServerAliveCountMax 6",
        "  Compression yes",
        _end_marker(safe_name),
    ]
    return "\n".join(lines) + "\n"


def format_cloudflared_ssh_block(
    name: str,
    tunnel_hostname: str,
    identity_file: Path,
    cloudflared_bin: str | None = None,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
    *,
    pinned_host_key: bool = False,
) -> str:
    """Build an ~/.ssh/config block for a box exposed via Cloudflare Quick Tunnel."""
    safe_name = validate_box_name(name)
    safe_host = validate_hostname(tunnel_hostname, required_suffix=".trycloudflare.com")
    cf_path = cloudflared_bin or shutil.which("cloudflared") or "/opt/homebrew/bin/cloudflared"
    proxy_cmd = f"{_safe_proxy_arg(cf_path, 'binary')} access ssh --hostname %h"
    strict_mode = "yes" if pinned_host_key else "accept-new"
    lines = [
        _begin_marker(safe_name),
        f"Host {safe_name}",
        f"  HostName {safe_host}",
        "  User root",
        _identity_file_line(identity_file),
        "  IdentitiesOnly yes",
        f"  ProxyCommand {proxy_cmd}",
        f"  StrictHostKeyChecking {strict_mode}",
        _quoted_ssh_path_line("UserKnownHostsFile", known_hosts),
    ]
    if pinned_host_key:
        lines.append("  UpdateHostKeys no")
    lines.extend([
        "  LogLevel ERROR",
        "  ConnectTimeout 15",
        "  TCPKeepAlive yes",
        "  ServerAliveInterval 30",
        "  ServerAliveCountMax 6",
        "  Compression yes",
        _end_marker(safe_name),
    ])
    return "\n".join(lines) + "\n"


def format_tailscale_ssh_block(
    name: str,
    tailscale_hostname: str,
    identity_file: Path | None = None,
    known_hosts: Path = GBOX_KNOWN_HOSTS,
    *,
    pinned_host_key: bool = False,
) -> str:
    """Build an ~/.ssh/config block for a box reachable over Tailscale."""
    safe_name = validate_box_name(name)
    safe_host = validate_hostname(tailscale_hostname)
    strict_mode = "yes" if pinned_host_key else "accept-new"
    lines = [
        _begin_marker(safe_name),
        f"Host {safe_name}",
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
            f"  StrictHostKeyChecking {strict_mode}",
            _quoted_ssh_path_line("UserKnownHostsFile", known_hosts),
        ]
    )
    if pinned_host_key:
        lines.append("  UpdateHostKeys no")
    lines.extend(
        [
            "  LogLevel ERROR",
            "  ConnectTimeout 15",
            "  TCPKeepAlive yes",
            "  ServerAliveInterval 30",
            "  ServerAliveCountMax 6",
            "  Compression yes",
            _end_marker(safe_name),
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
    safe_name = validate_box_name(name)
    if not isinstance(studio_id, str) or not LIGHTNING_STUDIO_ID_RE.fullmatch(studio_id):
        raise ValueError(f"Invalid Lightning Studio ID: {studio_id!r}")
    key = identity_file or (Path.home() / ".ssh" / "lightning_ed25519")
    lines = [
        _begin_marker(safe_name),
        f"Host {safe_name}",
        "  HostName ssh.lightning.ai",
        f"  User s_{studio_id}",
        _identity_file_line(key),
        "  IdentitiesOnly yes",
        "  StrictHostKeyChecking accept-new",
        _quoted_ssh_path_line("UserKnownHostsFile", known_hosts),
        "  LogLevel ERROR",
        "  ConnectTimeout 15",
        "  TCPKeepAlive yes",
        "  ServerAliveInterval 30",
        "  ServerAliveCountMax 6",
        "  Compression yes",
        _end_marker(safe_name),
    ]
    return "\n".join(lines) + "\n"


_ANY_GBOX_BLOCK_RE = re.compile(
    r"(?ms)^# BEGIN gbox:([^\r\n]+)\r?\n.*?^# END gbox:\1(?:\r?\n|\Z)",
)


def upsert_ssh_block(name: str, block: str, ssh_config_path: Path = SSH_CONFIG_PATH) -> None:
    """Insert or replace the managed SSH config block for `name` before the first Host/Match block."""
    safe_name = validate_box_name(name)
    target = ssh_config_path.resolve() if ssh_config_path.is_symlink() else ssh_config_path
    with _ssh_config_lock(target):
        existing = target.read_text(encoding="utf-8") if target.exists() else ""
        cleaned = _block_pattern(safe_name).sub("", existing)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        block_clean = block.rstrip() + "\n"
        if not cleaned:
            new_content = block_clean
        else:
            match = _FIRST_SCOPE_RE.search(cleaned)
            if match is None:
                new_content = cleaned + "\n\n" + block_clean
            else:
                insert_at = match.start()
                for span in _ANY_GBOX_BLOCK_RE.finditer(cleaned):
                    if span.start() <= insert_at < span.end():
                        insert_at = span.start()
                        break
                if insert_at == 0:
                    new_content = block_clean + "\n" + cleaned + "\n"
                else:
                    preamble = cleaned[:insert_at].rstrip()
                    rest = cleaned[insert_at:].lstrip("\n")
                    new_content = preamble + "\n\n" + block_clean + "\n" + rest + "\n"
        _atomic_write_ssh_config(target, new_content)


def remove_ssh_block(name: str, ssh_config_path: Path = SSH_CONFIG_PATH) -> bool:
    """Remove the managed SSH config block for `name`. Returns True if found and removed."""
    safe_name = validate_box_name(name)
    target = ssh_config_path.resolve() if ssh_config_path.is_symlink() else ssh_config_path
    if not target.exists():
        return False
    with _ssh_config_lock(target):
        existing = target.read_text(encoding="utf-8")
        pattern = _block_pattern(safe_name)
        if not pattern.search(existing):
            return False
        updated = pattern.sub("\n", existing)
        updated = re.sub(r"\n{3,}", "\n\n", updated).strip()
        if updated:
            updated += "\n"
        _atomic_write_ssh_config(target, updated)
        return True
