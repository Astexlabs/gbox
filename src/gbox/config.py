"""Persistent configuration and box registry for gbox."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import stat
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

CONFIG_DIR = Path.home() / ".config" / "gbox"
CONFIG_FILE = CONFIG_DIR / "config.json"
BOXES_FILE = CONFIG_DIR / "boxes.json"

VALID_TRANSPORTS = {"auto", "tailscale", "cloudflared", "colab"}
REX_CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
TSKEY_RE = re.compile(r"tskey-[A-Za-z0-9_-]+")


def redact_secrets(text: str) -> str:
    """Redact Tailscale auth keys from logs and error messages."""
    return TSKEY_RE.sub("tskey-[REDACTED]", text)


def validate_rex_channel(channel: str) -> str:
    cleaned = channel.strip()
    if not REX_CHANNEL_RE.match(cleaned):
        raise ValueError(
            f"Invalid rex_channel '{channel}': use lowercase letters, digits, '.', '_', or '-'."
        )
    return cleaned


@contextlib.contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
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
    default_transport: str = "auto"  # auto | tailscale | cloudflared | colab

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
    """State record for a spawned Colab or Kaggle box."""

    name: str
    provider: str  # "colab" | "kaggle"
    accelerator: str
    transport: str  # "colab" | "cloudflared" | "tailscale"
    ssh_host: str
    rex_enabled: bool = True
    rex_endpoints: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    colab_session: str = ""
    kaggle_kernel_ref: str = ""
    tunnel_hostname: str = ""
    tailscale_hostname: str = ""
    rex_tailscale_url: str = ""
    idle_mins: int = 0
    max_hours: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BoxRecord:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        rec = cls(**valid)
        # Defend against leading-dash injection from tampered state files
        for field_name in ("name", "ssh_host", "colab_session", "kaggle_kernel_ref"):
            val = getattr(rec, field_name)
            if isinstance(val, str) and val.startswith("-"):
                raise ValueError(f"Unsafe leading-dash value in BoxRecord.{field_name}: {val!r}")
        return rec


def _atomic_write_json(path: Path, payload: Any, mode: int = 0o600) -> None:
    """Write JSON atomically with 0600 permissions from creation (no world-readable window)."""
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload, indent=2) + "\n")
        os.replace(tmp, target)
    except BaseException:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def load_config(config_file: Path = CONFIG_FILE) -> GboxConfig:
    if not config_file.exists():
        return GboxConfig()
    # Tighten permissions if file was left world/group-readable
    try:
        st = config_file.stat()
        if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            os.chmod(config_file, 0o600)
    except OSError:
        pass
    try:
        raw = json.loads(config_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return GboxConfig()
    valid = {k: v for k, v in raw.items() if k in GboxConfig.__dataclass_fields__}
    cfg = GboxConfig(**valid)
    cfg.rex_channel = validate_rex_channel(cfg.rex_channel)
    return cfg


def save_config(cfg: GboxConfig, config_file: Path = CONFIG_FILE) -> None:
    validate_rex_channel(cfg.rex_channel)
    with _file_lock(config_file.with_suffix(".lock")):
        _atomic_write_json(config_file, asdict(cfg), mode=0o600)


def load_boxes(boxes_file: Path = BOXES_FILE) -> dict[str, BoxRecord]:
    if not boxes_file.exists():
        return {}
    try:
        raw = json.loads(boxes_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        backup = boxes_file.with_suffix(f".corrupt.{int(time.time())}")
        try:
            boxes_file.rename(backup)
        except OSError:
            pass
        return {}
    except OSError:
        return {}
    result: dict[str, BoxRecord] = {}
    for name, item in raw.items():
        try:
            result[name] = BoxRecord.from_dict(item)
        except (TypeError, ValueError):
            continue
    return result


def save_boxes(boxes: dict[str, BoxRecord], boxes_file: Path = BOXES_FILE) -> None:
    payload = {name: rec.to_dict() for name, rec in boxes.items()}
    _atomic_write_json(boxes_file, payload, mode=0o600)


def upsert_box(record: BoxRecord, boxes_file: Path = BOXES_FILE) -> None:
    with _file_lock(boxes_file.with_suffix(".lock")):
        boxes = load_boxes(boxes_file)
        boxes[record.name] = record
        save_boxes(boxes, boxes_file)


def remove_box(name: str, boxes_file: Path = BOXES_FILE) -> BoxRecord | None:
    with _file_lock(boxes_file.with_suffix(".lock")):
        boxes = load_boxes(boxes_file)
        removed = boxes.pop(name, None)
        if removed is not None:
            save_boxes(boxes, boxes_file)
        return removed


def generate_box_name(provider: str, accelerator: str) -> str:
    """Generate a short, valid DNS/SSH/Rex box name like 'colab-t4-a1b2c3'."""
    acc = accelerator.lower().replace("nvidiatesla", "").replace("_", "-")
    acc = "".join(c for c in acc if c.isalnum() or c == "-").strip("-") or "cpu"
    suffix = secrets.token_hex(3)
    return f"{provider}-{acc}-{suffix}"


def validate_box_name(name: str) -> str:
    """Validate that a box name is safe for SSH Host, Rex label, and Tailscale hostname."""
    cleaned = name.strip().lower()
    if not cleaned:
        raise ValueError("Box name cannot be empty.")
    if not all(c.isalnum() or c == "-" for c in cleaned) or cleaned.startswith("-") or cleaned.endswith("-"):
        raise ValueError(
            f"Invalid box name '{name}': use lowercase letters, digits, and hyphens only."
        )
    if len(cleaned) > 40:
        raise ValueError(f"Box name '{name}' is too long (max 40 chars).")
    return cleaned
