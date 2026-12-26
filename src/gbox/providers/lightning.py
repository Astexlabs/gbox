"""Lightning AI provider backed by the `lightning` CLI."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from gbox.bootstrap import build_lightning_bootstrap_script
from gbox.config import (
    BoxRecord,
    GboxConfig,
    redact_secrets,
    validate_box_name,
    validate_lightning_teamspace,
)
from gbox.net import probe_ssh
from gbox.rex_client import RexError, find_rex_binary, register_host, unregister_host
from gbox.ssh_config import (
    LIGHTNING_STUDIO_ID_RE,
    format_lightning_ssh_block,
    remove_ssh_block,
    upsert_ssh_block,
)

LIGHTNING_SSH_KEY = Path.home() / ".ssh" / "lightning_ed25519"
LIGHTNING_CLOUD_URL = "https://platform.lightning.ai"
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")

LIGHTNING_VCPU_OPTIONS: tuple[tuple[int, str], ...] = (
    (2, "CPU_SMALL"),
    (4, "CPU"),
    (8, "CPU_X_8"),
    (16, "CPU_X_16"),
    (32, "DATA_PREP"),
    (64, "DATA_PREP_MAX"),
    (96, "DATA_PREP_ULTRA"),
)
LIGHTNING_VCPU_MACHINES: dict[str, str] = {
    str(vcpus): machine for vcpus, machine in LIGHTNING_VCPU_OPTIONS
}
LIGHTNING_VCPU_COUNTS: dict[str, int] = {
    machine: vcpus for vcpus, machine in LIGHTNING_VCPU_OPTIONS
}
LIGHTNING_GPU_MACHINES: tuple[str, ...] = (
    "T4_SMALL",
    "T4",
    "T4_X_2",
    "T4_X_4",
    "T4_X_8",
    "L4",
    "L4_X_2",
    "L4_X_4",
    "L4_X_8",
    "L40S",
    "L40S_X_2",
    "L40S_X_4",
    "L40S_X_8",
    "RTXP_6000",
    "RTXP_6000_X_2",
    "RTXP_6000_X_4",
    "RTXP_6000_X_8",
    "A100",
    "A100_X_2",
    "A100_X_4",
    "A100_X_8",
    "H100",
    "H100_X_2",
    "H100_X_4",
    "H100_X_8",
    "H200",
    "H200_X_2",
    "H200_X_4",
    "H200_X_8",
    "B200",
    "B200_X_8",
)
LIGHTNING_VCPU_ALIAS_MACHINES: tuple[tuple[str, str], ...] = (
    ("CPU_X_2", "CPU_SMALL"),
    ("CPU_X_4", "CPU"),
)
LIGHTNING_MACHINE_NAMES: tuple[str, ...] = (
    *(machine for _, machine in LIGHTNING_VCPU_OPTIONS),
    *LIGHTNING_GPU_MACHINES,
)
LIGHTNING_MACHINE_SET = set(LIGHTNING_MACHINE_NAMES)
_GPU_MACHINE_SET = set(LIGHTNING_GPU_MACHINES)

_MACHINE_ALIASES: dict[str, str] = {
    "CPU_X_2": "CPU_SMALL",
    "CPU_X_4": "CPU",
    "CPU_2": "CPU_SMALL",
    "CPU_4": "CPU",
    "CPU_8": "CPU_X_8",
    "CPU_16": "CPU_X_16",
    "CPU2": "CPU_SMALL",
    "CPU4": "CPU",
    "CPU8": "CPU_X_8",
    "CPU16": "CPU_X_16",
    "2VCPU": "CPU_SMALL",
    "4VCPU": "CPU",
    "8VCPU": "CPU_X_8",
    "16VCPU": "CPU_X_16",
    "32VCPU": "DATA_PREP",
    "64VCPU": "DATA_PREP_MAX",
    "96VCPU": "DATA_PREP_ULTRA",
    "RTX6000": "RTXP_6000",
    "RTXP6000": "RTXP_6000",
    "RTXPRO6000": "RTXP_6000",
    "RTX_PRO_6000": "RTXP_6000",
    "T4_1_SMALL": "T4_SMALL",
    "H200_141GB": "H200",
    "DATA_PREP_MID": "DATA_PREP",
    "DATA_PREP_MAX_LARGE": "DATA_PREP_MAX",
    "DATA_PREP_ULTRA_EXTRA_LARGE": "DATA_PREP_ULTRA",
    "DATA_LARGE": "DATA_PREP",
    "G4DN_2XLARGE": "T4",
    "N1_STANDARD_8": "T4",
    "G6_4XLARGE": "L4",
    "G2_STANDARD_8": "L4",
}
class LightningError(RuntimeError):
    """Raised when a Lightning AI CLI operation fails."""


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise LightningError("Lightning API redirected; refusing to forward credentials.")


_LIGHTNING_OPENER = urllib.request.build_opener(_RejectRedirects())


def _open_lightning_url(request: urllib.request.Request, timeout: float):
    return _LIGHTNING_OPENER.open(request, timeout=timeout)


def _normalize_machine_key(value: str) -> str:
    key = value.strip().upper()
    key = re.sub(r"[\s.-]+", "_", key).strip("_")
    if key.startswith("LIT_"):
        key = key[4:]
    if key.endswith("_1") and key[:-2] in _GPU_MACHINE_SET:
        key = key[:-2]
    key = key.replace("_141GB", "").replace("_180GB", "")
    return key


def _lookup_machine(key: str) -> str | None:
    if key in LIGHTNING_MACHINE_SET:
        return key
    if key in _MACHINE_ALIASES:
        return _MACHINE_ALIASES[key]
    match = re.fullmatch(r"([A-Z0-9_]+?)(?:X_|X|_X_|_)?(\d+)", key)
    if match:
        base, count = match.group(1), match.group(2)
        base = _MACHINE_ALIASES.get(base, base)
        if count == "1" and base in _GPU_MACHINE_SET:
            return base
        candidate = f"{base}_X_{count}"
        if candidate in LIGHTNING_MACHINE_SET:
            return candidate
    if key.endswith("_X_1") and key[:-4] in _GPU_MACHINE_SET:
        return key[:-4]
    return None


def resolve_lightning_machine(gpu: str | None, vcpu: str | int | None = None) -> str:
    if gpu is not None and vcpu is not None:
        raise LightningError("Specify either --gpu or --vcpu, not both.")
    if vcpu is not None:
        raw = str(vcpu).strip()
        if not raw.isdigit():
            raise LightningError(
                "Invalid --vcpu for Lightning. Choose from: 2, 4, 8, 16, 32, 64, 96."
            )
        machine = LIGHTNING_VCPU_MACHINES.get(raw)
        if machine is None:
            raise LightningError(
                "Invalid --vcpu for Lightning. Choose from: 2, 4, 8, 16, 32, 64, 96."
            )
        return machine
    if gpu is None or not str(gpu).strip():
        raise LightningError(
            "Invalid --gpu for Lightning. Run `gbox lightning gpus` for supported types."
        )
    raw = str(gpu).strip()
    if ":" in raw:
        base_raw, _, count_raw = raw.partition(":")
        base = resolve_lightning_machine(base_raw, None)
        if base in LIGHTNING_VCPU_COUNTS:
            raise LightningError("Use --vcpu N for Lightning vCPU machines.")
        count = count_raw.strip()
        if not count.isdigit():
            raise LightningError(f"Invalid --gpu count '{count_raw}' for Lightning.")
        if count == "1":
            return base
        candidate = f"{base}_X_{count}"
        if candidate in LIGHTNING_MACHINE_SET:
            return candidate
        raise LightningError(
            f"Invalid --gpu '{gpu}' for Lightning. Run `gbox lightning gpus` for supported types."
        )
    machine = _lookup_machine(_normalize_machine_key(raw))
    if machine is None:
        raise LightningError(
            f"Invalid --gpu for Lightning. Choose from: "
            f"{', '.join(LIGHTNING_MACHINE_NAMES[:9])}, or a GPU type from `gbox lightning gpus`."
        )
    return machine


def lightning_machine_kind(machine: str) -> str:
    return "vcpu" if machine in LIGHTNING_VCPU_COUNTS else "gpu"


def effective_lightning_teamspace(cfg: GboxConfig) -> str:
    return os.environ.get("LIGHTNING_TEAMSPACE", "").strip() or cfg.lightning_teamspace


def resolve_lightning_teamspace(cfg: GboxConfig) -> str:
    value = effective_lightning_teamspace(cfg)
    if not value:
        return ""
    try:
        return validate_lightning_teamspace(value)
    except ValueError as exc:
        raise LightningError(str(exc)) from exc


def require_lightning_binary() -> str:
    binary = shutil.which("lightning")
    if not binary:
        raise LightningError(
            "`lightning` CLI not found on PATH. Install it with "
            "`brew install lightning-ai/tap/lightning` or "
            "`curl -LsSf https://lightning.ai/cli/install.sh | sh`."
        )
    return binary


def lightning_version() -> str | None:
    binary = shutil.which("lightning")
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=5.0,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0:
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        if lines:
            return lines[0]
    return None


def lightning_auth_status() -> tuple[bool, str]:
    binary = shutil.which("lightning")
    if not binary:
        return False, "lightning CLI not found"
    try:
        proc = subprocess.run(
            [binary, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=10.0,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode == 0:
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in out.splitlines() if ln.strip()]
        return True, " · ".join(lines[:2]) or "configured"
    return False, _clean_error_text(out)


def _clean_error_text(text: str) -> str:
    cleaned = redact_secrets(_ANSI_RE.sub("", text or "").strip())
    for candidate in (cleaned, cleaned[cleaned.find("{"):] if "{" in cleaned else ""):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return _with_error_hints(str(err.get("message") or err.get("code") or cleaned))
            message = data.get("message")
            if isinstance(message, str):
                return _with_error_hints(message)
    if cleaned.lower().startswith("error:"):
        cleaned = cleaned[6:].strip()
    return _with_error_hints(cleaned)


def _with_error_hints(message: str) -> str:
    lower = message.lower()
    if "not logged in" in lower and "lightning login" not in lower:
        return f"{message} Run `lightning login` or set LIGHTNING_API_KEY."
    if "no teamspace configured" in lower and "gbox config set lightning_teamspace" not in lower:
        return (
            f"{message} Run `gbox config set lightning_teamspace owner/teamspace` "
            "or set LIGHTNING_TEAMSPACE."
        )
    return message


def _format_failure(args: list[str], proc: subprocess.CompletedProcess[str]) -> str:
    raw = (proc.stderr or proc.stdout or "").strip()
    msg = _clean_error_text(raw) if raw else f"exit {proc.returncode}"
    safe_parts = []
    for arg in args:
        cleaned = redact_secrets(arg)
        if len(cleaned) > 120:
            cleaned = cleaned[:117] + "..."
        safe_parts.append(cleaned)
    safe_args = " ".join(safe_parts)
    return f"lightning {safe_args} failed (exit {proc.returncode}): {msg}"


def _lightning_env(teamspace: str) -> dict[str, str]:
    env = os.environ.copy()
    if teamspace:
        env["LIGHTNING_TEAMSPACE"] = teamspace
    return env


def _run_lightning(
    args: list[str],
    *,
    timeout: float = 120.0,
    check: bool = True,
    teamspace: str = "",
) -> subprocess.CompletedProcess[str]:
    binary = require_lightning_binary()
    proc = subprocess.run(
        [binary, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_lightning_env(teamspace),
        stdin=subprocess.DEVNULL,
    )
    if check and proc.returncode != 0:
        raise LightningError(_format_failure(args, proc))
    return proc


def _parse_json_output(text: str, what: str) -> Any:
    raw = (text or "").strip()
    if not raw:
        raise LightningError(f"Unexpected {what} output: (empty)")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        if "temporarily unavailable" in raw.lower():
            first = raw.splitlines()[0].strip()
            raise LightningError(redact_secrets(first)) from exc
        raise LightningError(
            f"Unexpected {what} output: {redact_secrets(raw[:200])}"
        ) from exc


def _studio_info_from_obj(data: object, name: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise LightningError(f"Unexpected Lightning studio output for '{name}'.")
    if isinstance(data.get("error"), dict):
        err = data["error"]
        raise LightningError(str(err.get("message") or err.get("code") or data))
    if isinstance(data.get(name), dict):
        return data[name]
    if isinstance(data.get("name"), str) and isinstance(data.get("id"), str):
        return data
    values = [v for v in data.values() if isinstance(v, dict)]
    if len(values) == 1:
        return values[0]
    raise LightningError(f"Unexpected Lightning studio output for '{name}'.")


def get_lightning_studio(name: str, teamspace: str = "") -> dict[str, Any]:
    proc = _run_lightning(
        ["studio", "get", name, "-o", "json"],
        timeout=30.0,
        teamspace=teamspace,
    )
    data = _parse_json_output(proc.stdout, "Lightning studio")
    return _studio_info_from_obj(data, name)


def get_lightning_studio_by_id(studio_id: str, teamspace: str = "") -> dict[str, Any] | None:
    proc = _run_lightning(
        ["studio", "from-id", studio_id, "-o", "json"],
        timeout=30.0,
        check=False,
        teamspace=teamspace,
    )
    if proc.returncode != 0:
        if _is_missing_studio(proc):
            return None
        raise LightningError(
            _format_failure(["studio", "from-id", studio_id, "-o", "json"], proc)
        )
    data = _parse_json_output(proc.stdout, "Lightning studio")
    info = _studio_info_from_obj(data, studio_id)
    returned_id = str(info.get("id") or "").strip()
    if returned_id and returned_id != studio_id:
        raise LightningError("Lightning Studio ID mismatch in API response.")
    return info


def list_lightning_studios(teamspace: str = "") -> dict[str, dict[str, Any]]:
    proc = _run_lightning(
        ["studio", "list", "-o", "json"],
        timeout=30.0,
        teamspace=teamspace,
    )
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    data = _parse_json_output(raw, "Lightning studio list")
    if isinstance(data, dict):
        if isinstance(data.get("error"), dict):
            err = data["error"]
            raise LightningError(str(err.get("message") or err.get("code") or data))
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    if isinstance(data, list):
        result: dict[str, dict[str, Any]] = {}
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                result[item["name"]] = item
        return result
    raise LightningError("Unexpected Lightning studio list output.")


def _lookup_teamspace_name(project_id: str) -> str:
    if not project_id:
        return ""
    try:
        proc = _run_lightning(
            ["teamspace", "list", "-o", "json"],
            timeout=20.0,
            check=False,
        )
        if proc.returncode != 0:
            return ""
        data = _parse_json_output(proc.stdout, "Lightning teamspaces")
    except (LightningError, subprocess.SubprocessError, OSError, ValueError):
        return ""
    entries: list[tuple[str, dict[str, Any]]] = []
    if isinstance(data, dict):
        entries = [(str(k), v) for k, v in data.items() if isinstance(v, dict)]
    elif isinstance(data, list):
        entries = [
            (str(item.get("name") or ""), item)
            for item in data
            if isinstance(item, dict)
        ]
    matches = [
        name
        for name, info in entries
        if str(info.get("id") or "") == project_id and name
    ]
    if len(matches) != 1:
        return ""
    try:
        return validate_lightning_teamspace(matches[0])
    except ValueError:
        return ""


def ensure_lightning_ssh_key() -> tuple[Path, str]:
    key = LIGHTNING_SSH_KEY
    pub = Path(f"{key}.pub")
    try:
        key.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(key.parent, 0o700)
    except OSError as exc:
        raise LightningError(f"Could not prepare {key.parent}: {exc}") from exc
    if not key.exists():
        ssh_keygen = shutil.which("ssh-keygen")
        if not ssh_keygen:
            raise LightningError("`ssh-keygen` not found on PATH; cannot create ~/.ssh/lightning_ed25519.")
        try:
            proc = subprocess.run(
                [
                    ssh_keygen,
                    "-t",
                    "ed25519",
                    "-f",
                    str(key),
                    "-N",
                    "",
                    "-C",
                    f"lightning@{socket.gethostname()}",
                ],
                capture_output=True,
                text=True,
                timeout=30.0,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LightningError(f"Could not generate Lightning SSH key: {exc}") from exc
        if proc.returncode != 0:
            raise LightningError(
                f"Could not generate Lightning SSH key: "
                f"{_clean_error_text(proc.stderr or proc.stdout)}"
            )
    try:
        os.chmod(key, 0o600)
        if pub.exists():
            os.chmod(pub, 0o644)
    except OSError:
        pass
    if not pub.exists():
        ssh_keygen = shutil.which("ssh-keygen")
        if not ssh_keygen:
            raise LightningError("`ssh-keygen` not found on PATH; cannot read Lightning SSH key.")
        try:
            proc = subprocess.run(
                [ssh_keygen, "-y", "-f", str(key)],
                capture_output=True,
                text=True,
                timeout=15.0,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LightningError(f"Could not read Lightning SSH key: {exc}") from exc
        if proc.returncode != 0 or not proc.stdout.strip():
            raise LightningError(
                f"Could not read Lightning SSH key {key}: "
                f"{_clean_error_text(proc.stderr or proc.stdout)}"
            )
        try:
            pub.write_text(proc.stdout.strip() + "\n", encoding="utf-8")
            os.chmod(pub, 0o644)
        except OSError as exc:
            raise LightningError(f"Could not write {pub}: {exc}") from exc
    try:
        pubkey = pub.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise LightningError(f"Could not read {pub}: {exc}") from exc
    if not pubkey.startswith("ssh-ed25519 "):
        raise LightningError(
            f"Lightning requires an Ed25519 SSH key at {key}. "
            "Remove or replace it with an ssh-ed25519 key."
        )
    return key, pubkey


def register_lightning_ssh_key(pubkey: str, *, token: str | None = None) -> None:
    if token is None:
        proc = _run_lightning(["auth", "token"], timeout=20.0)
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        token = lines[-1] if lines else ""
        if not token:
            raise LightningError(
                "Lightning CLI did not return an auth token. "
                "Run `lightning login` or set LIGHTNING_API_KEY."
            )
    base_url = os.environ.get("LIGHTNING_CLOUD_URL", LIGHTNING_CLOUD_URL).rstrip("/")
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise LightningError("Invalid LIGHTNING_CLOUD_URL.")
    fingerprint = hashlib.sha256(pubkey.strip().encode("utf-8")).hexdigest()[:8]
    payload = json.dumps(
        {
            "name": f"lightning@{socket.gethostname()}-{fingerprint}",
            "public_key": pubkey.strip(),
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/v1/ssh-keys",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "gbox",
        },
    )
    try:
        with _open_lightning_url(request, 15.0) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="ignore")
        except OSError:
            raw = ""
        msg = _clean_error_text(raw or str(exc))
        lower = msg.lower()
        duplicate = exc.code == 409 or any(
            phrase in lower
            for phrase in (
                "key already exists",
                "key already registered",
                "public key already",
                "duplicate key",
                "duplicate public key",
                "already exists for this key",
            )
        )
        if duplicate:
            return
        raise LightningError(f"Could not register Lightning SSH key: {msg}") from exc
    except urllib.error.URLError as exc:
        raise LightningError(f"Could not register Lightning SSH key: {exc}") from exc
    except (TimeoutError, OSError) as exc:
        raise LightningError(f"Could not register Lightning SSH key: {exc}") from exc


def _proc_output(proc: subprocess.CompletedProcess[str]) -> str:
    return (proc.stderr or proc.stdout or "").strip()


def _is_missing_studio(proc_or_text: object) -> bool:
    text = (
        _proc_output(proc_or_text)
        if isinstance(proc_or_text, subprocess.CompletedProcess)
        else str(proc_or_text)
    )
    lower = _ANSI_RE.sub("", text).lower()
    if re.search(r"\bno studio\b", lower):
        return True
    if re.search(
        r"\bstudio\b.{0,120}\b(not found|does not exist|doesn't exist)\b",
        lower,
        re.DOTALL,
    ):
        return True
    if re.search(r"cloudspaces/[^\s\"']*.{0,80}\b404\b", lower, re.DOTALL):
        return True
    return False


def _failure_detail(proc: subprocess.CompletedProcess[str], fallback: str) -> str:
    cleaned = _clean_error_text(_proc_output(proc))
    if cleaned:
        return cleaned
    return f"{fallback} (exit {proc.returncode})"


def lightning_ssh_key_ready() -> bool:
    pub = Path(f"{LIGHTNING_SSH_KEY}.pub")
    try:
        return pub.read_text(encoding="utf-8").strip().startswith("ssh-ed25519 ")
    except OSError:
        return False


def spawn_lightning(
    *,
    name: str,
    cfg: GboxConfig,
    gpu: str | None = None,
    vcpu: str | int | None = None,
    transport: str = "auto",
    interruptible: bool = False,
    install_rex: bool = True,
    idle_mins: int | None = None,
    max_hours: float | None = None,
    boot_timeout: int = 600,
    on_status: Callable[[str], None] | None = None,
) -> BoxRecord:
    status = on_status or (lambda _msg: None)
    name = validate_box_name(name)
    if transport not in {"auto", "lightning"}:
        raise LightningError(
            f"Unsupported Lightning transport '{transport}'. Use: auto, lightning."
        )
    machine = resolve_lightning_machine(gpu, vcpu)
    if idle_mins is not None and idle_mins < 0:
        raise ValueError("--idle-mins must be >= 0.")
    if max_hours is not None:
        seconds = max_hours * 3600
        if not math.isfinite(seconds) or seconds < 1:
            raise ValueError("--hours must be at least 1 second (>= 0.00028 hours).")
    if not math.isfinite(boot_timeout) or boot_timeout <= 0:
        raise ValueError("--timeout must be > 0 and representable in seconds.")
    require_lightning_binary()
    teamspace = resolve_lightning_teamspace(cfg)

    status(f"Checking Lightning Studio availability for '{name}'...")
    existing = list_lightning_studios(teamspace)
    if name in existing:
        raise LightningError(
            f"Lightning Studio '{name}' already exists. "
            f"Pick another box name or delete it with `lightning studio delete {name} -y`."
        )

    key_path, pubkey = ensure_lightning_ssh_key()

    created = False
    ssh_block_written = False
    registered_rex = False
    try:
        status(f"Creating Lightning Studio '{name}' ({machine})...")
        try:
            _run_lightning(
                ["studio", "create", "--name", name],
                timeout=120.0,
                teamspace=teamspace,
            )
        except subprocess.TimeoutExpired as exc:
            created = True
            raise LightningError(
                f"Timed out creating Lightning Studio '{name}'; attempting cleanup."
            ) from exc
        created = True
        status(f"Starting Lightning Studio '{name}' on {machine}...")
        start_args = ["studio", "start", name, "--machine", machine]
        if interruptible:
            start_args.append("--interruptible")
        if max_hours is not None:
            start_args.extend(["--max-runtime", str(int(max_hours * 3600))])
        try:
            _run_lightning(start_args, timeout=float(boot_timeout), teamspace=teamspace)
        except subprocess.TimeoutExpired as exc:
            raise LightningError(
                f"Timed out after {boot_timeout}s waiting for Lightning Studio "
                f"'{name}' ({machine}) to start. Try a smaller machine or raise --timeout."
            ) from exc
        except LightningError as exc:
            text = str(exc)
            lower = text.lower()
            if max_hours is None and any(
                marker in lower
                for marker in ("max runtime", "max-runtime", "max_runtime")
            ):
                raise LightningError(
                    f"{text}\nHint: pass --hours N to set Lightning max-runtime."
                ) from exc
            raise

        status(f"Reading Lightning Studio details for '{name}'...")
        info = get_lightning_studio(name, teamspace)
        studio_id = str(info.get("id") or "").strip()
        if not studio_id or not LIGHTNING_STUDIO_ID_RE.fullmatch(studio_id):
            raise LightningError(f"Lightning Studio '{name}' returned an invalid studio ID.")
        studio_status = str(info.get("status") or "").strip().lower()
        if studio_status and studio_status not in {"running", "completed"}:
            raise LightningError(
                f"Lightning Studio '{name}' is not running after start (status: {studio_status})."
            )

        if not teamspace:
            teamspace = _lookup_teamspace_name(str(info.get("teamspace") or ""))

        if idle_mins is not None:
            status(f"Configuring Lightning auto-sleep for '{name}'...")
            if idle_mins == 0:
                _run_lightning(
                    ["studio", "set-auto-sleep", name, "false"],
                    timeout=30.0,
                    teamspace=teamspace,
                )
            else:
                _run_lightning(
                    ["studio", "set-auto-sleep-time", name, str(int(idle_mins * 60))],
                    timeout=30.0,
                    teamspace=teamspace,
                )
                _run_lightning(
                    ["studio", "set-auto-sleep", name, "true"],
                    timeout=30.0,
                    teamspace=teamspace,
                )

        registration_error = ""
        try:
            status("Registering Lightning SSH key...")
            register_lightning_ssh_key(pubkey)
        except (LightningError, subprocess.SubprocessError, OSError) as exc:
            registration_error = str(exc) or exc.__class__.__name__

        status(f"Configuring ~/.ssh/config host '{name}'...")
        upsert_ssh_block(
            name,
            format_lightning_ssh_block(
                name=name,
                studio_id=studio_id,
                identity_file=key_path,
            ),
        )
        ssh_block_written = True
        status(f"Verifying SSH connectivity to '{name}'...")
        ok, err = probe_ssh(name, retries=8, delay=3.0, overall_timeout=75.0)
        if not ok:
            detail = f"Lightning SSH endpoint did not become reachable: {err}"
            if registration_error:
                detail += f"\nSSH key registration failed: {registration_error}"
            detail += (
                f"\nEnsure {key_path}.pub is registered at Lightning AI Global settings > Keys > SSH keys."
            )
            raise LightningError(detail)

        rex_endpoints: list[str] = []
        rex_registered = False
        if install_rex:
            status(f"Bootstrapping '{name}' (Rex)...")
            script = build_lightning_bootstrap_script(
                box_name=name,
                install_rex=True,
                rex_channel=cfg.rex_channel,
            )
            encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
            command = (
                "python3 -c \"import base64; "
                f"exec(base64.b64decode('{encoded}'))\""
            )
            try:
                proc = _run_lightning(
                    ["studio", "run", name, command],
                    timeout=600.0,
                    teamspace=teamspace,
                )
            except subprocess.TimeoutExpired as exc:
                raise LightningError(
                    f"Timed out bootstrapping Lightning Studio '{name}' (Rex install)."
                ) from exc
            out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if "GBOX_READY_REX=" not in out and "GBOX_READY_ALL=1" not in out:
                tail = redact_secrets(out.strip()[-1200:])
                raise LightningError(
                    f"Lightning bootstrap did not report readiness.\n{tail or '(no output)'}"
                )
            rex_endpoints.append(f"ssh://{name}")

        if install_rex and find_rex_binary():
            status(f"Registering '{name}' in Rex hosts...")
            try:
                register_host(name, rex_endpoints)
            except RexError:
                rex_registered = False
            else:
                rex_registered = True
                registered_rex = True
    except BaseException:
        if created:
            status(f"Rolling back Lightning Studio '{name}' after failure...")
            try:
                proc = _run_lightning(
                    ["studio", "delete", name, "-y"],
                    check=False,
                    timeout=45.0,
                    teamspace=teamspace,
                )
                if proc.returncode != 0 and not _is_missing_studio(proc):
                    status(f"Rollback warning: {_clean_error_text(_proc_output(proc))}")
            except Exception as exc:
                status(f"Rollback warning: {redact_secrets(str(exc))}")
        if ssh_block_written:
            try:
                remove_ssh_block(name)
            except Exception as cleanup_exc:
                status(f"Cleanup warning: {redact_secrets(str(cleanup_exc))}")
        if registered_rex:
            try:
                unregister_host(name)
            except Exception as cleanup_exc:
                status(f"Cleanup warning: {redact_secrets(str(cleanup_exc))}")
        raise

    return BoxRecord(
        name=name,
        provider="lightning",
        accelerator=machine,
        transport="lightning",
        ssh_host=name,
        rex_enabled=rex_registered,
        rex_endpoints=rex_endpoints,
        lightning_studio_id=studio_id,
        lightning_teamspace=teamspace,
        idle_mins=idle_mins or 0,
        max_hours=max_hours or 0.0,
    )


def cleanup_lightning_local(
    record: BoxRecord,
    status: Callable[[str], None] | None = None,
) -> None:
    quiet = status or (lambda _msg: None)
    try:
        remove_ssh_block(record.name)
    except Exception as exc:
        quiet(f"Cleanup warning: {redact_secrets(str(exc))}")
    if record.rex_enabled:
        try:
            unregister_host(record.name)
        except Exception as exc:
            quiet(f"Cleanup warning: {redact_secrets(str(exc))}")


def stop_lightning(
    record: BoxRecord,
    *,
    on_status: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    status = on_status or (lambda _msg: None)
    remote_ok = True
    detail = ""
    teamspace = record.lightning_teamspace or ""
    teamspace_invalid = False
    if teamspace:
        try:
            teamspace = validate_lightning_teamspace(teamspace)
        except ValueError as exc:
            remote_ok = False
            detail = str(exc)
            teamspace_invalid = True
            teamspace = ""

    if teamspace_invalid:
        return remote_ok, detail

    if not shutil.which("lightning"):
        remote_ok = False
        detail = detail or "`lightning` CLI not found on PATH; kept local entries"
    else:
        if record.lightning_studio_id:
            try:
                verified = get_lightning_studio_by_id(record.lightning_studio_id, teamspace)
            except (LightningError, subprocess.SubprocessError, OSError) as exc:
                return False, str(exc)
            if verified is None:
                cleanup_lightning_local(record, status)
                return True, ""
            actual_name = str(verified.get("name") or "").strip()
            if actual_name and actual_name != record.name:
                return (
                    False,
                    f"Lightning Studio ID '{record.lightning_studio_id}' belongs to "
                    f"'{actual_name}', not '{record.name}'. Refusing to stop by name.",
                )
        status(f"Stopping Lightning Studio '{record.name}'...")
        try:
            stop_proc = _run_lightning(
                ["studio", "stop", record.name],
                check=False,
                timeout=120.0,
                teamspace=teamspace,
            )
            if stop_proc.returncode != 0 and not _is_missing_studio(stop_proc):
                remote_ok = False
                detail = _failure_detail(stop_proc, "lightning studio stop failed")
        except (OSError, subprocess.SubprocessError, LightningError) as exc:
            remote_ok = False
            detail = str(exc)

        status(f"Deleting Lightning Studio '{record.name}'...")
        try:
            delete_proc = _run_lightning(
                ["studio", "delete", record.name, "-y"],
                check=False,
                timeout=60.0,
                teamspace=teamspace,
            )
            if delete_proc.returncode != 0 and not _is_missing_studio(delete_proc):
                remote_ok = False
                detail = _failure_detail(delete_proc, "lightning studio delete failed")
            else:
                remote_ok = True
                detail = ""
        except (OSError, subprocess.SubprocessError, LightningError) as exc:
            remote_ok = False
            detail = str(exc)

    if remote_ok:
        cleanup_lightning_local(record, status)
    return remote_ok, detail


def fetch_lightning_logs(record: BoxRecord) -> str:
    if record.lightning_studio_id:
        info = get_lightning_studio_by_id(record.lightning_studio_id, record.lightning_teamspace)
        if info is None:
            raise LightningError(f"Lightning Studio '{record.name}' not found.")
        actual_name = str(info.get("name") or "").strip()
        if actual_name and actual_name != record.name:
            raise LightningError(
                f"Lightning Studio ID '{record.lightning_studio_id}' belongs to "
                f"'{actual_name}', not '{record.name}'."
            )
        return redact_secrets(json.dumps(info, indent=2))
    proc = _run_lightning(
        ["studio", "get", record.name, "-o", "json"],
        timeout=30.0,
        teamspace=record.lightning_teamspace,
    )
    raw = _ANSI_RE.sub("", (proc.stdout or proc.stderr or "").strip())
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return redact_secrets(raw)
    return redact_secrets(json.dumps(data, indent=2))


def _month_start_iso() -> str:
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.strftime("%Y-%m-%dT%H:%M:%SZ")


def _organization_entries(data: object) -> list[tuple[str, dict[str, Any]]]:
    entries: list[tuple[str, dict[str, Any]]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, dict):
                entries.append((str(value.get("name") or key), value))
    elif isinstance(data, list):
        for value in data:
            if isinstance(value, dict) and isinstance(value.get("name"), str):
                entries.append((value["name"], value))
    return entries


def _teamspace_owner_name(teamspace: str) -> str:
    if not teamspace:
        return ""
    if "/" in teamspace:
        return teamspace.split("/", 1)[0]
    try:
        proc = _run_lightning(
            ["teamspace", "owner", teamspace, "-o", "json"],
            timeout=20.0,
            check=False,
        )
        if proc.returncode != 0:
            return ""
        data = _parse_json_output(proc.stdout, "Lightning teamspace owner")
    except (LightningError, subprocess.SubprocessError, OSError, ValueError):
        return ""
    if isinstance(data, str):
        return data.strip()
    if isinstance(data, dict):
        name = data.get("name") or data.get("display_name") or data.get("displayName")
        if isinstance(name, str):
            return name.strip()
    return ""


def _is_permission_denied(message: str) -> bool:
    lower = message.lower()
    return bool(re.search(r"\b403\b", lower)) or any(
        marker in lower
        for marker in ("unauthorized", "forbidden", "permission_denied", "permission denied")
    )


def _finite_num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _select_lightning_org(teamspace: str = "") -> str:
    proc = _run_lightning(
        ["organization", "list", "-o", "json"],
        timeout=25.0,
        teamspace=teamspace,
    )
    orgs = _organization_entries(_parse_json_output(proc.stdout, "Lightning organizations"))
    if not orgs:
        raise LightningError("No Lightning organization found.")
    owner = _teamspace_owner_name(teamspace)
    owned = [entry for entry in orgs if owner and entry[0] == owner]
    personal = [entry for entry in orgs if entry[1].get("is_personal") is True]
    org_name = (owned or personal or orgs)[0][0]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", org_name):
        raise LightningError("Unexpected Lightning organization name.")
    return org_name


def _query_lightning_activity(
    org_name: str,
    month_start: str,
    teamspace: str = "",
) -> dict[str, Any]:
    proc = _run_lightning(
        [
            "organization",
            "get-activity",
            org_name,
            "--start",
            month_start,
            "-o",
            "json",
        ],
        timeout=25.0,
        teamspace=teamspace,
    )
    data = _parse_json_output(proc.stdout, "Lightning billing activity")
    if not isinstance(data, dict):
        raise LightningError("Unexpected Lightning billing activity output.")
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    raw_usage = data.get("usage")
    if isinstance(raw_usage, list):
        for item in raw_usage:
            if not isinstance(item, dict):
                continue
            rname = str(item.get("resource_name") or item.get("resourceName") or "-")
            rtype = str(item.get("resource_type") or item.get("resourceType") or "-")
            key = (rname, rtype)
            entry = grouped.setdefault(
                key,
                {
                    "resource_name": rname,
                    "resource_type": rtype,
                    "billed_time_seconds": 0.0,
                    "cost": 0.0,
                    "saved_cost": 0.0,
                },
            )
            for field, camel in (
                ("billed_time_seconds", "billedTimeSeconds"),
                ("cost", "cost"),
                ("saved_cost", "savedCost"),
            ):
                raw_val = item.get(field) if field in item else item.get(camel)
                fval = _finite_num(raw_val)
                if fval is None:
                    continue
                if field == "billed_time_seconds" and fval < 0:
                    continue
                updated = entry[field] + fval
                if math.isfinite(updated):
                    entry[field] = updated
    rows = sorted(
        grouped.values(),
        key=lambda row: (-row["cost"], -row["billed_time_seconds"], row["resource_name"]),
    )
    total_cost = _finite_num(data.get("total_cost") if "total_cost" in data else data.get("totalCost"))
    total_saved = _finite_num(
        data.get("total_saved_cost") if "total_saved_cost" in data else data.get("totalSavedCost")
    )
    return {
        "org": org_name,
        "period_start": month_start,
        "total_cost": total_cost,
        "total_saved_cost": total_saved,
        "has_more": bool(data.get("has_more")),
        "usage": rows,
    }


def _query_lightning_credits(
    teamspace: str = "",
    *,
    org_name: str | None = None,
    month_start: str | None = None,
) -> list[dict[str, Any]]:
    resolved_org = org_name or _select_lightning_org(teamspace)
    start = month_start or _month_start_iso()
    summary_proc = _run_lightning(
        [
            "organization",
            "get-monthly-summary",
            resolved_org,
            "--start",
            start,
            "-o",
            "json",
        ],
        timeout=25.0,
        teamspace=teamspace,
    )
    data = _parse_json_output(summary_proc.stdout, "Lightning monthly summary")
    if isinstance(data, dict):
        for key in ("monthly_summaries", "monthlySummaries"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise LightningError("Unexpected Lightning monthly summary output.")
    rows: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "period_start": str(
                    item.get("period_start") or item.get("periodStart") or ""
                ),
                "period_end": str(item.get("period_end") or item.get("periodEnd") or ""),
                "total_credits_purchased": item.get(
                    "total_credits_purchased", item.get("totalCreditsPurchased")
                ),
                "total_credits_remaining": item.get(
                    "total_credits_remaining", item.get("totalCreditsRemaining")
                ),
            }
        )
    return rows


def query_lightning_usage(teamspace: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {
        "studios": [],
        "studios_error": None,
        "credits": [],
        "credits_error": None,
        "activity": None,
    }
    try:
        studios = list_lightning_studios(teamspace)
        rows: list[dict[str, Any]] = []
        for name in sorted(studios):
            info = studios[name]
            rows.append(
                {
                    "name": name,
                    "status": str(info.get("status") or ""),
                    "machine": str(info.get("machine") or ""),
                    "auto_sleep": info.get("auto_sleep"),
                    "auto_sleep_time": info.get("auto_sleep_time"),
                    "teamspace": str(info.get("teamspace") or ""),
                }
            )
        result["studios"] = rows
    except (LightningError, OSError, subprocess.SubprocessError) as exc:
        result["studios_error"] = redact_secrets(str(exc))
    month_start = _month_start_iso()
    org_name = ""
    try:
        org_name = _select_lightning_org(teamspace)
        result["credits"] = _query_lightning_credits(
            teamspace, org_name=org_name, month_start=month_start
        )
    except (LightningError, OSError, subprocess.SubprocessError, ValueError) as exc:
        err_text = redact_secrets(str(exc))
        if org_name and _is_permission_denied(err_text):
            try:
                result["activity"] = _query_lightning_activity(
                    org_name, month_start, teamspace
                )
            except (LightningError, OSError, subprocess.SubprocessError, ValueError):
                result["credits_error"] = err_text
        else:
            result["credits_error"] = err_text
    return result
