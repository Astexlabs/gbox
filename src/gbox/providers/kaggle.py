"""Kaggle provider backed by `kaggle` CLI (`kaggle kernels push/status/logs/delete`)."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from gbox.bootstrap import build_kaggle_bootstrap_script
from gbox.config import BoxRecord, GboxConfig, redact_secrets
from gbox.net import poll_ntfy_rendezvous, probe_ssh, wait_for_dns
from gbox.rex_client import RexError, find_rex_binary, register_host, unregister_host, validate_rex_endpoint
from gbox.ssh_config import (
    clear_known_host,
    format_cloudflared_ssh_block,
    format_tailscale_ssh_block,
    pin_known_host,
    remove_ssh_block,
    upsert_ssh_block,
    validate_hostname,
    validate_ssh_host_key,
)

KAGGLE_ACCELERATORS: dict[str, str] = {
    "T4": "NvidiaTeslaT4",
    "T4X2": "NvidiaTeslaT4",
    "NVIDIATESLAT4": "NvidiaTeslaT4",
    "P100": "NvidiaTeslaP100",
    "NVIDIATESLAP100": "NvidiaTeslaP100",
    "TPU": "TpuV5E8",
    "V5E8": "TpuV5E8",
    "TPUV5E8": "TpuV5E8",
}
VALID_KAGGLE_TPUS = {"TPU", "V5E8", "TPUV5E8"}
VALID_KAGGLE_GPUS = (set(KAGGLE_ACCELERATORS) - VALID_KAGGLE_TPUS) | {"CPU"}
KAGGLE_GPUS: tuple[str, ...] = ("T4", "T4X2", "P100", "CPU")
KAGGLE_TPUS: tuple[str, ...] = ("V5E8",)


class KaggleError(RuntimeError):
    """Raised when a Kaggle CLI operation fails."""


def require_kaggle_binary() -> str:
    binary = shutil.which("kaggle")
    if not binary:
        raise KaggleError("`kaggle` CLI not found on PATH. Install it with `uv tool install kaggle`.")
    return binary


def detect_kaggle_username() -> str:
    """Read the authenticated Kaggle username from env or ~/.kaggle credentials."""
    if os.environ.get("KAGGLE_USERNAME"):
        return os.environ["KAGGLE_USERNAME"].strip()

    kaggle_dir = Path.home() / ".kaggle"
    for filename in ("credentials.json", "kaggle.json"):
        path = kaggle_dir / filename
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                user = data.get("username")
                if user:
                    return str(user).strip()
            except (json.JSONDecodeError, OSError):
                continue

    raise KaggleError(
        "Could not determine Kaggle username from ~/.kaggle/credentials.json, ~/.kaggle/kaggle.json, "
        "or KAGGLE_USERNAME."
    )


def resolve_kaggle_accelerator(gpu: str | None, tpu: str | None) -> tuple[str | None, bool, bool, str]:
    """Resolve CLI flags into (accelerator_id, enable_gpu, enable_tpu, display_label)."""
    if gpu is not None and tpu is not None:
        raise KaggleError("Specify either --gpu or --tpu, not both.")
    if tpu is not None:
        key = tpu.upper()
        if key == "TPU-V5E8":
            key = "TPUV5E8"
        if key not in VALID_KAGGLE_TPUS:
            raise KaggleError(f"Invalid --tpu for Kaggle. Choose from: {', '.join(sorted(VALID_KAGGLE_TPUS))}.")
        acc = KAGGLE_ACCELERATORS[key]
        return acc, False, True, acc
    if gpu is not None:
        key = gpu.upper()
        if key not in VALID_KAGGLE_GPUS:
            raise KaggleError(f"Invalid --gpu for Kaggle. Choose from: {', '.join(sorted(VALID_KAGGLE_GPUS))}.")
        if key != "CPU":
            return KAGGLE_ACCELERATORS[key], True, False, gpu.upper()
    return None, False, False, "CPU"


def _run_kaggle(args: list[str], *, timeout: float = 120.0, check: bool = True) -> subprocess.CompletedProcess[str]:
    binary = require_kaggle_binary()
    proc = subprocess.run(
        [binary, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        msg = redact_secrets((proc.stderr or proc.stdout or "").strip())
        raise KaggleError(f"kaggle {' '.join(args)} failed (exit {proc.returncode}): {msg}")
    return proc


def _parse_kaggle_quota(text: str, kind: str) -> tuple[str, str] | None:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == kind.upper():
            return parts[2], parts[4]
    return None


def _fetch_kaggle_quota(kind: str) -> tuple[str, str] | None:
    try:
        proc = _run_kaggle(["quota"], check=False, timeout=20.0)
        if proc.returncode != 0:
            return None
        return _parse_kaggle_quota(proc.stdout or proc.stderr or "", kind)
    except (KaggleError, OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return None


def _fetch_kaggle_log_tail(kernel_ref: str) -> str:
    try:
        proc = _run_kaggle(["kernels", "logs", kernel_ref], check=False, timeout=30.0)
    except Exception:
        return ""
    return redact_secrets((proc.stdout or proc.stderr or "").strip()[-1200:])


def _quota_is_zero(remaining: str) -> bool:
    match = re.search(r"[0-9]*\.?[0-9]+", remaining)
    return bool(match) and float(match.group()) == 0.0


def _kaggle_wait_hint(last_state: str, name: str) -> tuple[str, str]:
    state = last_state.upper()
    if "QUEUED" in state:
        return (
            "the kernel stayed queued — Kaggle GPU capacity or weekly quota is the usual bottleneck (see `gbox kaggle usage` for remaining hours)",
            f"retry with `gbox kaggle spawn {name}`, raise --timeout, or switch GPU (`gbox kaggle gpus`, e.g. `--gpu T4X2`)",
        )
    if "RUNNING" in state:
        return (
            "the kernel started but its bootstrap/tunnel never signalled ready — the logs below show where it stopped",
            f"retry with `gbox kaggle spawn {name}`; if it repeats, fix the bootstrap cause shown in the logs",
        )
    if not last_state.strip():
        return (
            "Kaggle never reported a status for this kernel — a credentials or visibility problem is likely (see `gbox doctor`, or re-run `kaggle auth login`)",
            f"fix auth, then retry with `gbox kaggle spawn {name}`",
        )
    return (
        "the kernel did not become ready in time — the logs below may show why",
        f"retry with `gbox kaggle spawn {name}`",
    )


def parse_kaggle_log_markers(log_text: str) -> dict[str, str]:
    """Extract GBOX_READY_* markers from Kaggle kernel logs."""
    markers: dict[str, str] = {}
    for key in ("GBOX_READY_SSH_CF", "GBOX_READY_SSH_TS", "GBOX_READY_REX", "GBOX_READY_ALL"):
        matches = re.findall(rf"{key}=([^\s\"'\\]+)", log_text)
        if matches:
            markers[key] = matches[-1]
    return markers


def spawn_kaggle(
    *,
    name: str,
    cfg: GboxConfig,
    gpu: str | None = None,
    tpu: str | None = None,
    transport: str = "auto",
    install_rex: bool = True,
    max_hours: float = 8.0,
    idle_mins: int = 30,
    boot_timeout: int = 300,
    on_status: Callable[[str], None] | None = None,
) -> BoxRecord:
    """Push a private Kaggle kernel, wait for HMAC-verified tunnel + Rex readiness, and register locally."""
    status = on_status or (lambda _msg: None)
    accelerator_id, enable_gpu, enable_tpu, acc_label = resolve_kaggle_accelerator(gpu, tpu)
    require_kaggle_binary()
    username = detect_kaggle_username()
    identity_file = cfg.resolved_ssh_key()
    ssh_pubkey = cfg.resolved_ssh_pubkey().read_text(encoding="utf-8").strip()

    ts_key = cfg.effective_tailscale_auth_key()
    # Security (C1): Kaggle `auto` defaults to zero-secret `cloudflared` so Tailscale keys
    # are never embedded in Kaggle kernel source unless `--transport tailscale` is explicit.
    if transport in {"auto", "cloudflared"}:
        effective_transport = "cloudflared"
    elif transport == "tailscale":
        if not ts_key:
            raise KaggleError(
                "Tailscale transport requested, but no Tailscale auth key is configured. "
                "Run `gbox config set tailscale_auth_key tskey-auth-...` or set GBOX_TS_AUTHKEY."
            )
        effective_transport = "tailscale"
    else:
        raise KaggleError(f"Unsupported Kaggle transport '{transport}'. Use: auto, cloudflared, tailscale.")

    if effective_transport == "cloudflared" and not shutil.which("cloudflared"):
        raise KaggleError(
            "`cloudflared` not found on PATH (needed for ProxyCommand). Install with `brew install cloudflared`."
        )

    slug = f"gbox-{name}"
    kernel_ref = f"{username}/{slug}"
    ntfy_topic = f"gbox-{secrets.token_hex(16)}"
    hmac_secret = secrets.token_hex(32)

    script_src = build_kaggle_bootstrap_script(
        box_name=name,
        ssh_pubkey=ssh_pubkey,
        transport=effective_transport,
        install_rex=install_rex,
        rex_channel=cfg.rex_channel,
        tailscale_auth_key=ts_key if effective_transport == "tailscale" else "",
        ntfy_topic=ntfy_topic,
        hmac_secret=hmac_secret,
        max_hours=max_hours,
        idle_mins=idle_mins,
    )

    metadata = {
        "id": kernel_ref,
        "title": slug,
        "code_file": "bootstrap.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": enable_gpu,
        "enable_tpu": enable_tpu,
        "enable_internet": True,
        "dataset_sources": [],
        "competition_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }

    if enable_gpu or enable_tpu:
        kind = "TPU" if enable_tpu else "GPU"
        quota = _fetch_kaggle_quota(kind)
        if quota is not None:
            remaining, refresh_at = quota
            if _quota_is_zero(remaining):
                raise KaggleError(
                    f"Kaggle {kind} quota exhausted: {remaining} remaining (refreshes {refresh_at}).\n"
                    f"Likely cause: weekly {kind} hours are used up, so new kernels queue instead of starting.\n"
                    f"Try: wait for the refresh, run a CPU box (`gbox kaggle spawn {name} --gpu CPU`), "
                    f"or use Colab (`gbox colab spawn {name}`). See `gbox kaggle usage` for current usage."
                )
            status(f"Kaggle {kind} quota: {remaining} remaining (refreshes {refresh_at})")

    with tempfile.TemporaryDirectory(prefix=f"gbox-kaggle-{name}-") as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "kernel-metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        (tmp_path / "bootstrap.py").write_text(script_src, encoding="utf-8")

        push_args = ["kernels", "push", "-p", str(tmp_path)]
        if accelerator_id:
            push_args.extend(["--accelerator", accelerator_id])
        if max_hours:
            push_args.extend(["--timeout", str(int(max_hours * 3600))])

        status(f"Pushing private Kaggle kernel '{kernel_ref}' ({acc_label}, {effective_transport})...")
        _run_kaggle(push_args, timeout=120.0)

    # Everything after push rolls back the Kaggle kernel + local SSH/Rex on failure
    pinned_host = ""
    try:
        status(f"Waiting for Kaggle kernel '{kernel_ref}' to boot and open tunnel...")
        boot_start = time.time()
        deadline = boot_start + boot_timeout
        markers: dict[str, str] = {}
        last_state = ""
        last_status_poll = 0.0

        while time.time() < deadline:
            now = time.time()
            elapsed = int(now - boot_start)
            elapsed_str = f"{elapsed // 60}m {elapsed % 60:02d}s / {boot_timeout // 60}m {boot_timeout % 60:02d}s"
            # Poll expensive `kaggle kernels status` only every ~16s; poll cheap ntfy every 2s
            if now - last_status_poll >= 16.0:
                last_status_poll = now
                st_proc = _run_kaggle(["kernels", "status", kernel_ref], check=False, timeout=25.0)
                st_out = (st_proc.stdout + "\n" + st_proc.stderr).strip()
                if st_out and "404 client error" not in st_out.lower():
                    last_state = st_out.splitlines()[-1]
                    status(f"Kaggle status ({elapsed_str}): {last_state}")

                lowered = st_out.lower()
                if (
                    "kernelworkerstatus.error" in lowered
                    or "kernelworkerstatus.cancel" in lowered
                    or "kernelworkerstatus.complete" in lowered
                ):
                    tail = _fetch_kaggle_log_tail(kernel_ref)
                    raise KaggleError(
                        f"Kaggle kernel '{kernel_ref}' ended unexpectedly: {st_out}\n"
                        f"The kernel was rolled back (delete attempted) after this failure.\n"
                        f"Try: retry with `gbox kaggle spawn {name}`; if it ends again, the logs below show the bootstrap error.\n"
                        f"--- Logs ---\n{tail or '(no logs captured)'}"
                    )
            elif last_state:
                status(f"Kaggle status ({elapsed_str}): {last_state}")

            payload = poll_ntfy_rendezvous(ntfy_topic, hmac_secret=hmac_secret, timeout=3.0)
            if payload and payload.get("ready") is True:
                if effective_transport == "cloudflared":
                    cf_val = payload.get("ssh_cf")
                    if isinstance(cf_val, str) and cf_val:
                        markers["GBOX_READY_SSH_CF"] = validate_hostname(
                            cf_val, required_suffix=".trycloudflare.com"
                        )
                    hk_val = payload.get("ssh_host_key")
                    if isinstance(hk_val, str) and hk_val:
                        markers["GBOX_READY_SSH_HOSTKEY"] = validate_ssh_host_key(hk_val)
                elif effective_transport == "tailscale":
                    ts_val = payload.get("ssh_ts")
                    if isinstance(ts_val, str) and ts_val:
                        markers["GBOX_READY_SSH_TS"] = validate_hostname(ts_val)
                rex_val = payload.get("rex")
                if isinstance(rex_val, str) and rex_val:
                    if rex_val == "ssh":
                        markers["GBOX_READY_REX"] = "ssh"
                    elif effective_transport == "tailscale":
                        markers["GBOX_READY_REX"] = validate_rex_endpoint(
                            rex_val, required_suffix=".ts.net"
                        )
                markers["GBOX_READY_ALL"] = "1"
                break
            time.sleep(2.0)
        else:
            tail = _fetch_kaggle_log_tail(kernel_ref)
            cause, try_hint = _kaggle_wait_hint(last_state, name)
            raise KaggleError(
                f"Timed out after {boot_timeout}s waiting for Kaggle kernel '{kernel_ref}' to become ready.\n"
                f"Last Kaggle status: {last_state or 'never reported'}\n"
                f"Likely cause: {cause}\n"
                f"Try: {try_hint}\n"
                f"The kernel was rolled back (delete attempted) after this failure, so "
                f"`kaggle kernels status {kernel_ref}` will not find it.\n"
                + (f"--- Logs (tail) ---\n{tail}" if tail else "--- Logs (tail) ---\n(no logs captured)")
            )

        tunnel_hostname = markers.get("GBOX_READY_SSH_CF", "")
        ts_hostname = markers.get("GBOX_READY_SSH_TS", "")
        ssh_host_key = markers.get("GBOX_READY_SSH_HOSTKEY", "")
        rex_marker = markers.get("GBOX_READY_REX", "")
        rex_ts_url = rex_marker if rex_marker.startswith("https://") else ""

        status(f"Configuring ~/.ssh/config host '{name}'...")
        if effective_transport == "tailscale" and ts_hostname:
            clear_known_host(ts_hostname)
            ssh_block = format_tailscale_ssh_block(
                name=name,
                tailscale_hostname=ts_hostname,
                identity_file=identity_file,
            )
        elif tunnel_hostname:
            if not ssh_host_key:
                raise KaggleError(
                    "Kaggle readiness payload did not include an SSH host key for cloudflared pinning."
                )
            pinned_host = tunnel_hostname
            pin_known_host(tunnel_hostname, ssh_host_key)
            ssh_block = format_cloudflared_ssh_block(
                name=name,
                tunnel_hostname=tunnel_hostname,
                identity_file=identity_file,
                pinned_host_key=True,
            )
        else:
            raise KaggleError(f"Kaggle kernel booted but no SSH endpoint was reported: {markers}")

        upsert_ssh_block(name, ssh_block)

        if tunnel_hostname:
            status(f"Waiting for DNS propagation of '{tunnel_hostname}'...")
            wait_for_dns(tunnel_hostname, timeout=30.0, extra_delay=1.0)

        status(f"Verifying SSH connectivity to '{name}'...")
        ssh_ok, last_ssh_err = probe_ssh(name, retries=5, delay=2.0, overall_timeout=45.0)
        if not ssh_ok:
            raise KaggleError(f"Kaggle SSH endpoint did not become reachable: {last_ssh_err}")
    except BaseException:
        status(f"Rolling back Kaggle kernel '{kernel_ref}' after failure...")
        try:
            _run_kaggle(["kernels", "delete", "-y", kernel_ref], check=False, timeout=30.0)
        except Exception:
            pass
        if pinned_host:
            clear_known_host(pinned_host)
        remove_ssh_block(name)
        unregister_host(name)
        raise

    # Best-effort Rex registration
    rex_endpoints: list[str] = []
    rex_registered = install_rex
    if install_rex:
        if rex_ts_url:
            rex_endpoints.append(rex_ts_url)
        rex_endpoints.append(f"ssh://{name}")
        if find_rex_binary():
            status(f"Registering '{name}' in Rex hosts...")
            try:
                register_host(name, rex_endpoints)
            except RexError:
                rex_registered = False

    return BoxRecord(
        name=name,
        provider="kaggle",
        accelerator=acc_label,
        transport=effective_transport,
        ssh_host=name,
        rex_enabled=rex_registered,
        rex_endpoints=rex_endpoints,
        kaggle_kernel_ref=kernel_ref,
        tunnel_hostname=tunnel_hostname,
        tailscale_hostname=ts_hostname,
        rex_tailscale_url=rex_ts_url,
        idle_mins=idle_mins,
        max_hours=max_hours,
    )


def stop_kaggle(
    record: BoxRecord,
    *,
    on_status: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Gracefully stop a running Kaggle box via SSH stop signal, delete temp kernel, and clean up.

    Returns (remote_ok, detail_message).
    """
    status = on_status or (lambda _msg: None)
    remote_ok = True
    detail = ""

    status(f"Sending stop signal to Kaggle box '{record.name}'...")
    try:
        subprocess.run(
            [
                "ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "--",
                record.ssh_host,
                "mkdir -p /run/gbox && touch /run/gbox/stop /tmp/.gbox_stop",
            ],
            capture_output=True,
            text=True,
            timeout=12.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass

    if record.kaggle_kernel_ref:
        if shutil.which("kaggle"):
            status(f"Deleting temporary Kaggle kernel '{record.kaggle_kernel_ref}'...")
            try:
                proc = _run_kaggle(["kernels", "delete", "-y", record.kaggle_kernel_ref], check=False, timeout=30.0)
                if proc.returncode != 0:
                    out = (proc.stderr or proc.stdout or "").strip()
                    if "404" not in out and "not found" not in out.lower():
                        remote_ok = False
                        detail = redact_secrets(out) or f"kaggle delete exited {proc.returncode}"
            except (OSError, subprocess.SubprocessError) as exc:
                remote_ok = False
                detail = str(exc)
        else:
            remote_ok = False
            detail = "`kaggle` CLI not found on PATH; cleaned local entries only"

    if record.tunnel_hostname:
        clear_known_host(record.tunnel_hostname)
    if record.tailscale_hostname:
        clear_known_host(record.tailscale_hostname)
    remove_ssh_block(record.name)
    if record.rex_enabled:
        unregister_host(record.name)
    return remote_ok, detail


def fetch_kaggle_logs(record: BoxRecord) -> str:
    """Fetch execution logs for a Kaggle box's kernel (with secrets redacted)."""
    if not record.kaggle_kernel_ref:
        raise KaggleError(f"Box '{record.name}' has no Kaggle kernel ref recorded.")
    proc = _run_kaggle(["kernels", "logs", record.kaggle_kernel_ref], check=False, timeout=30.0)
    return redact_secrets((proc.stdout or proc.stderr or "").strip())
