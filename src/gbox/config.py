"""Persistent configuration and box registry for gbox."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import stat
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

CONFIG_DIR = Path.home() / ".config" / "gbox"
CONFIG_FILE = CONFIG_DIR / "config.json"
BOXES_FILE = CONFIG_DIR / "boxes.json"

VALID_TRANSPORTS = {"auto", "tailscale", "cloudflared", "colab", "lightning"}
REX_CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
TEAMSPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,127})?$")
TSKEY_RE = re.compile(r"tskey-(?!auth-\.\.\.)[A-Za-z0-9_-]{8,}")
BOX_NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", re.IGNORECASE | re.ASCII)
LIGHTNING_STUDIO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def redact_secrets(text: str) -> str:
    """Redact provider credentials from logs and error messages."""
    redacted = text
    for env_name in ("GBOX_TS_AUTHKEY", "TS_AUTHKEY", "LIGHTNING_API_KEY", "LIGHTNING_AUTH_TOKEN"):
        secret = os.environ.get(env_name, "").strip()
        if len(secret) >= 8 and secret in redacted:
            redacted = redacted.replace(secret, "[REDACTED]")
    return TSKEY_RE.sub("tskey-[REDACTED]", redacted)


def validate_rex_channel(channel: str) -> str:
    if not isinstance(channel, str):
        raise ValueError("rex_channel must be a string.")
    cleaned = channel.strip()
    if not REX_CHANNEL_RE.match(cleaned):
        raise ValueError(
            f"Invalid rex_channel '{channel}': use lowercase letters, digits, '.', '_', or '-'."
        )
    return cleaned


def validate_ssh_key_setting(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("ssh_key must be a string.")
    cleaned = value.strip()
    if (
        any(ord(ch) < 32 or 127 <= ord(ch) <= 0x9F or ch in ('"', "\\") for ch in cleaned)
        or "${" in cleaned
    ):
        raise ValueError("ssh_key must be a path without control characters, quotes, backslashes, or ${}.")
    return cleaned


def validate_lightning_teamspace(teamspace: str) -> str:
    if not isinstance(teamspace, str):
        raise ValueError("lightning_teamspace must be a string.")
    cleaned = teamspace.strip()
    if not TEAMSPACE_RE.fullmatch(cleaned):
        raise ValueError(
            "Invalid lightning_teamspace: use a teamspace name or owner/teamspace without whitespace."
        )
    return cleaned


_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


@contextlib.contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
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


@dataclass
class GboxConfig:
    """User-configurable defaults for gbox."""

    ssh_key: str = ""
    tailscale_auth_key: str = ""
    tailnet_domain: str = ""
    rex_channel: str = "preview"
    default_colab_gpu: str = "T4"
    default_kaggle_gpu: str = "T4"
    default_kaggle_idle_mins: int = 30
    default_lightning_machine: str = "CPU"
    lightning_teamspace: str = ""
    lightning_ssh_key: str = ""
    default_transport: str = "auto"  # auto | tailscale | cloudflared | colab | lightning

    def resolved_ssh_key(self) -> Path:
        """Return the SSH private key path to use."""
        if self.ssh_key:
            return Path(self.ssh_key).expanduser()
        ssh_dir = Path.home() / ".ssh"
        for candidate in ("id_ed25519", "id_ecdsa", "id_rsa"):
            p = ssh_dir / candidate
            if p.exists():
                return p
        return ssh_dir / "id_ed25519"

    def resolved_ssh_pubkey(self) -> Path:
        """Return the matching SSH public key path."""
        priv = self.resolved_ssh_key()
        pub = Path(f"{priv}.pub")
        if pub.exists():
            return pub
        raise FileNotFoundError(
            f"SSH public key not found at {pub}. "
            "Run `ssh-keygen -t ed25519` or set `gbox config set ssh_key <path>`."
        )

    def effective_tailscale_auth_key(self) -> str:
        """Return Tailscale auth key from env var or config."""
        return os.environ.get("GBOX_TS_AUTHKEY") or os.environ.get("TS_AUTHKEY") or self.tailscale_auth_key


@dataclass
class BoxRecord:
    """State record for a spawned Colab, Kaggle, or Lightning box."""

    name: str
    provider: str  # "colab" | "kaggle" | "lightning"
    accelerator: str
    transport: str  # "colab" | "cloudflared" | "tailscale" | "lightning"
    ssh_host: str
    rex_enabled: bool = True
    rex_endpoints: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    colab_session: str = ""
    kaggle_kernel_ref: str = ""
    tunnel_hostname: str = ""
    tailscale_hostname: str = ""
    rex_tailscale_url: str = ""
    lightning_studio_id: str = ""
    lightning_teamspace: str = ""
    cloned_from: str = ""
    idle_mins: int = 0
    max_hours: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if isinstance(self.max_hours, float) and not math.isfinite(self.max_hours):
            data["max_hours"] = 0.0
        return data

    @classmethod
    def from_dict(cls, data: object) -> BoxRecord:
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        rec = cls(**valid)
        for field_name in (
            "name", "provider", "accelerator", "transport", "ssh_host", "created_at",
            "colab_session", "kaggle_kernel_ref", "tunnel_hostname", "tailscale_hostname",
            "rex_tailscale_url", "lightning_studio_id", "lightning_teamspace", "cloned_from",
        ):
            value = getattr(rec, field_name)
            if not isinstance(value, str) or "\x00" in value:
                raise ValueError(f"{field_name} must be a string without NUL characters")
        if not rec.name.strip() or not rec.ssh_host.strip():
            raise ValueError("name and ssh_host must be nonempty")
        for field_name in (
            "name", "ssh_host", "colab_session", "kaggle_kernel_ref",
            "lightning_studio_id", "lightning_teamspace", "cloned_from",
        ):
            if getattr(rec, field_name).lstrip().startswith("-"):
                raise ValueError(f"unsafe leading dash in {field_name}")
        if any(ord(ch) < 32 or 127 <= ord(ch) <= 0x9F for ch in rec.cloned_from):
            raise ValueError("cloned_from must not contain control characters")
        if not isinstance(rec.rex_endpoints, list) or not all(
            isinstance(endpoint, str)
            and not endpoint.lstrip().startswith("-")
            and not any(ord(ch) < 32 or 127 <= ord(ch) <= 0x9F for ch in endpoint)
            for endpoint in rec.rex_endpoints
        ):
            raise ValueError("rex_endpoints must be a list of safe strings")
        if any(ord(ch) < 32 or 127 <= ord(ch) <= 0x9F for ch in rec.name) or any(
            ord(ch) < 32 or 127 <= ord(ch) <= 0x9F for ch in rec.ssh_host
        ):
            raise ValueError("name and ssh_host must not contain control characters")
        if type(rec.rex_enabled) is not bool or type(rec.idle_mins) is not int:
            raise ValueError("rex_enabled must be a boolean and idle_mins must be an integer")
        if type(rec.max_hours) not in (int, float):
            raise ValueError("max_hours must be a number")
        if rec.idle_mins < 0:
            raise ValueError("idle_mins must be nonnegative")
        if rec.lightning_teamspace:
            rec.lightning_teamspace = validate_lightning_teamspace(rec.lightning_teamspace)
        if rec.lightning_studio_id and not LIGHTNING_STUDIO_ID_RE.fullmatch(
            rec.lightning_studio_id
        ):
            raise ValueError("invalid lightning_studio_id")
        return rec


def _atomic_write_json(path: Path, payload: Any, mode: int = 0o600) -> None:
    """Write JSON atomically with 0600 permissions from creation (no world-readable window)."""
    _atomic_write(path, (json.dumps(payload, indent=2) + "\n").encode("utf-8"), mode)


def _atomic_write(path: Path, contents: bytes, mode: int = 0o600) -> None:
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(contents)
        os.replace(tmp, target)
    except BaseException:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def _warn(path: Path, message: str) -> None:
    print(f"Warning: {path.name}: {message}", file=sys.stderr)


def _backup_corrupt_file(path: Path, contents: bytes) -> None:
    digest = hashlib.sha256(contents).hexdigest()[:16]
    backup = path.with_suffix(f".corrupt.{digest}")
    try:
        if not backup.exists():
            _atomic_write(backup, contents)
            _warn(path, f"backed up invalid data to {backup.name}.")
    except OSError as exc:
        _warn(path, f"could not back up invalid data: {exc}")


def _read_json_object(path: Path) -> tuple[dict[str, Any], bytes] | None:
    try:
        contents = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        _warn(path, f"could not read file: {exc}")
        return None
    try:
        raw = json.loads(contents.decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("expected a JSON object")
    except (ValueError, RecursionError):
        _warn(path, "invalid data, expected a JSON object.")
        _backup_corrupt_file(path, contents)
        return None
    return raw, contents


def load_config(config_file: Path = CONFIG_FILE) -> GboxConfig:
    # Tighten permissions safely via fd (no lstat->chmod symlink TOCTOU)
    try:
        fd = os.open(config_file, os.O_RDONLY | _O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode) and (st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    except OSError:
        pass
    cfg = GboxConfig()
    loaded = _read_json_object(config_file)
    if loaded is None:
        return cfg
    raw, contents = loaded
    invalid = []
    for key in GboxConfig.__dataclass_fields__:
        if key not in raw:
            continue
        value = raw[key]
        if type(value) is not type(getattr(cfg, key)) or (isinstance(value, str) and "\x00" in value):
            invalid.append(key)
            continue
        if key == "rex_channel":
            try:
                value = validate_rex_channel(value)
            except ValueError:
                invalid.append(key)
                continue
        if key in {"ssh_key", "lightning_ssh_key"} and value:
            try:
                value = validate_ssh_key_setting(value)
            except ValueError:
                invalid.append(key)
                continue
        if key == "lightning_teamspace" and value:
            try:
                value = validate_lightning_teamspace(value)
            except ValueError:
                invalid.append(key)
                continue
        setattr(cfg, key, value)
    if invalid:
        _warn(config_file, f"using defaults for invalid fields: {', '.join(invalid)}.")
        _backup_corrupt_file(config_file, contents)
    return cfg


def _lock_path_for(path: Path) -> Path:
    target = path.resolve() if path.is_symlink() else path
    return target.with_name(f"{target.name}.lock")


def save_config(cfg: GboxConfig, config_file: Path = CONFIG_FILE) -> None:
    cfg.rex_channel = validate_rex_channel(cfg.rex_channel)
    if cfg.lightning_teamspace:
        cfg.lightning_teamspace = validate_lightning_teamspace(cfg.lightning_teamspace)
    if cfg.ssh_key:
        cfg.ssh_key = validate_ssh_key_setting(cfg.ssh_key)
    if cfg.lightning_ssh_key:
        cfg.lightning_ssh_key = validate_ssh_key_setting(cfg.lightning_ssh_key)
    with _file_lock(_lock_path_for(config_file)):
        _atomic_write_json(config_file, asdict(cfg), mode=0o600)


def load_boxes(boxes_file: Path = BOXES_FILE) -> dict[str, BoxRecord]:
    loaded = _read_json_object(boxes_file)
    if loaded is None:
        return {}
    raw, contents = loaded
    result: dict[str, BoxRecord] = {}
    invalid = False
    for name, item in raw.items():
        try:
            rec = BoxRecord.from_dict(item)
            if rec.name in result:
                raise ValueError("duplicate box name")
        except (TypeError, ValueError):
            _warn(boxes_file, f"skipping invalid box record {short_name(name)!r}.")
            invalid = True
            continue
        result[rec.name] = rec
    if invalid:
        _backup_corrupt_file(boxes_file, contents)
    return result


def save_boxes(boxes: dict[str, BoxRecord], boxes_file: Path = BOXES_FILE) -> None:
    payload = {name: rec.to_dict() for name, rec in boxes.items()}
    _atomic_write_json(boxes_file, payload, mode=0o600)


def upsert_box(record: BoxRecord, boxes_file: Path = BOXES_FILE) -> None:
    with _file_lock(_lock_path_for(boxes_file)):
        boxes = load_boxes(boxes_file)
        boxes[record.name] = record
        save_boxes(boxes, boxes_file)


def remove_box(name: str, boxes_file: Path = BOXES_FILE) -> BoxRecord | None:
    with _file_lock(_lock_path_for(boxes_file)):
        boxes = load_boxes(boxes_file)
        removed = boxes.pop(name, None)
        if removed is not None:
            save_boxes(boxes, boxes_file)
        return removed


def generate_box_name(provider: str, accelerator: str) -> str:
    """Generate a short, valid DNS/SSH/Rex box name like 'colab-t4-a1b2c3'."""
    acc = accelerator.lower().replace("nvidiatesla", "").replace("_", "-")
    acc = re.sub(r"[^a-z0-9-]", "", acc).strip("-") or "cpu"
    suffix = secrets.token_hex(3)
    return f"{provider}-{acc}-{suffix}"


def short_name(name: str) -> str:
    return f"{name[:117]}..." if len(name) > 120 else name


def validate_box_name(name: str) -> str:
    """Validate that a box name is safe for SSH Host, Rex label, and Tailscale hostname."""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Box name cannot be empty.")
    if not BOX_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid box name {short_name(name)!r}: use ASCII letters, digits, and hyphens."
        )
    if len(cleaned) > 40:
        raise ValueError(f"Box name {short_name(name)!r} is too long (max 40 chars).")
    return cleaned.lower()
