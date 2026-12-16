"""Google Colab provider backed by `google-colab-cli` (`colab`)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from gbox.bootstrap import build_colab_bootstrap_script
from gbox.config import BoxRecord, GboxConfig, redact_secrets
from gbox.net import probe_ssh, wait_for_dns
from gbox.rex_client import RexError, find_rex_binary, register_host, unregister_host
from gbox.ssh_config import (
    clear_known_host,
    format_cloudflared_ssh_block,
    format_colab_ssh_block,
    format_tailscale_ssh_block,
    remove_ssh_block,
    upsert_ssh_block,
)

COLAB_GPUS: tuple[str, ...] = ("T4", "L4", "G4", "A100", "H100")
COLAB_TPUS: tuple[str, ...] = ("v5e1", "v6e1")
VALID_COLAB_GPUS = set(COLAB_GPUS)
VALID_COLAB_TPUS = set(COLAB_TPUS)


class ColabError(RuntimeError):
    """Raised when a Colab CLI operation fails."""


def resolve_colab_accelerator(gpu: str | None, tpu: str | None) -> tuple[list[str], str]:
    if gpu is not None and tpu is not None:
        raise ColabError("Specify either --gpu or --tpu, not both.")
    if tpu is not None:
        tpu_val = tpu.lower()
        if tpu_val not in VALID_COLAB_TPUS:
            raise ColabError(f"Invalid --tpu for Colab. Choose from: {', '.join(sorted(VALID_COLAB_TPUS))}.")
        return ["--tpu", tpu_val], f"TPU-{tpu_val}"
    if gpu is None or gpu.upper() == "CPU":
        return [], "CPU"
    gpu_val = gpu.upper()
    if gpu_val not in VALID_COLAB_GPUS:
        raise ColabError(f"Invalid --gpu for Colab. Choose from: CPU, {', '.join(sorted(VALID_COLAB_GPUS))}.")
    return ["--gpu", gpu_val], gpu_val


def require_colab_binary() -> str:
    binary = shutil.which("colab")
    if not binary:
        raise ColabError(
            "`colab` CLI not found on PATH. Install it with `uv tool install google-colab-cli`."
        )
    return binary


def _run_colab(args: list[str], *, timeout: float = 180.0, check: bool = True) -> subprocess.CompletedProcess[str]:
    binary = require_colab_binary()
    proc = subprocess.run(
        [binary, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        msg = redact_secrets((proc.stderr or proc.stdout or "").strip())
        safe_args = redact_secrets(" ".join(args))
        raise ColabError(f"colab {safe_args} failed (exit {proc.returncode}): {msg}")
    return proc


def spawn_colab(
    *,
    name: str,
    cfg: GboxConfig,
    gpu: str | None = None,
    tpu: str | None = None,
    high_mem: bool = False,
    transport: str = "auto",
    install_rex: bool = True,
    on_status: Callable[[str], None] | None = None,
) -> BoxRecord:
    """Spawn a Colab runtime, configure working SSH (auto-falling back if 403), and bootstrap Rex."""
    status = on_status or (lambda _msg: None)
    if transport not in {"auto", "tailscale", "cloudflared", "colab"}:
        raise ColabError(
            f"Unsupported Colab transport '{transport}'. Use: auto, tailscale, cloudflared, colab."
        )
    accelerator_args, accelerator = resolve_colab_accelerator(gpu, tpu)
    colab_bin = require_colab_binary()
    identity_file = cfg.resolved_ssh_key()
    ssh_pubkey = cfg.resolved_ssh_pubkey().read_text(encoding="utf-8").strip()

    ts_key = cfg.effective_tailscale_auth_key()
    if transport == "tailscale" and not ts_key:
        raise ColabError(
            "Tailscale transport requested, but no Tailscale auth key is configured. "
            "Run `gbox config set tailscale_auth_key tskey-auth-...` or set GBOX_TS_AUTHKEY."
        )
    if transport == "cloudflared" and not shutil.which("cloudflared"):
        raise ColabError("`cloudflared` not found on PATH. Install with `brew install cloudflared`.")

    new_args = ["new", "-s", name, *accelerator_args]
    if high_mem:
        new_args.append("--high-mem")

    status(f"Creating Colab session '{name}' ({accelerator})...")
    try:
        _run_colab(new_args, timeout=180.0)
    except subprocess.TimeoutExpired as exc:
        raise ColabError(
            f"Timed out waiting for Google Colab to assign a {accelerator} runtime (180s). "
            "Colab's free-tier GPU pool may be temporarily at capacity — retry shortly or try `--gpu CPU`."
        ) from exc

    # Everything after `colab new` rolls back the remote runtime + local SSH/Rex on failure
    try:
        need_sshd_tunnel: str | None = None
        effective_transport = "colab"

        if transport == "tailscale" or (transport == "auto" and bool(ts_key)):
            need_sshd_tunnel = "tailscale"
            effective_transport = "tailscale"
        elif transport == "cloudflared":
            need_sshd_tunnel = "cloudflared"
            effective_transport = "cloudflared"
        else:
            clear_known_host(f"colab-{name}")
            ssh_block = format_colab_ssh_block(
                name=name,
                colab_session=name,
                identity_file=identity_file,
                colab_bin=colab_bin,
            )
            upsert_ssh_block(name, ssh_block)
            status(f"Testing native Colab SSH on '{name}'...")
            ok, err = probe_ssh(name, retries=1, overall_timeout=15.0)
            if not ok:
                if transport == "colab":
                    raise ColabError(f"Native Colab SSH failed: {err}")
                if not shutil.which("cloudflared"):
                    raise ColabError(
                        f"Native Colab SSH was refused ({err}), and `cloudflared` is not installed for fallback. "
                        "Install with `brew install cloudflared` or configure a Tailscale auth key."
                    )
                status("Native Colab SSH unavailable (falling back to sshd + cloudflared)...")
                need_sshd_tunnel = "cloudflared"
                effective_transport = "cloudflared"

        tunnel_hostname = ""
        ts_hostname = ""
        rex_ts_url = ""

        if need_sshd_tunnel or install_rex:
            use_rex_ts = effective_transport == "tailscale" and bool(ts_key)
            ts_host = f"{name}-rex" if use_rex_ts else None
            status(f"Bootstrapping '{name}' ({effective_transport}" + (" + Rex" if install_rex else "") + ")...")
            script = build_colab_bootstrap_script(
                box_name=name,
                ssh_pubkey=ssh_pubkey,
                setup_sshd_tunnel=need_sshd_tunnel,
                install_rex=install_rex,
                rex_channel=cfg.rex_channel,
                tailscale_hostname=ts_host,
            )
            with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
                tf.write(script)
                script_path = Path(tf.name)
            try:
                exec_args = ["exec", "-s", name, "--timeout", "300", "-f", str(script_path)]
                if ts_key and (need_sshd_tunnel == "tailscale" or use_rex_ts):
                    exec_args.extend(["--env", f"GBOX_TS_AUTHKEY={ts_key}"])
                res = _run_colab(exec_args, timeout=330.0)
                out = res.stdout
                m_cf = re.search(r"GBOX_READY_SSH_CF=([^\s\"'\\]+)", out)
                if m_cf:
                    tunnel_hostname = m_cf.group(1)
                m_ts = re.search(r"GBOX_READY_SSH_TS=([^\s\"'\\]+)", out)
                if m_ts:
                    ts_hostname = m_ts.group(1)
                m_rex = re.search(r"GBOX_READY_REX=([^\s\"'\\]+)", out)
                if m_rex and m_rex.group(1).startswith("https://"):
                    rex_ts_url = m_rex.group(1)
            finally:
                script_path.unlink(missing_ok=True)

        if effective_transport == "cloudflared":
            if not tunnel_hostname:
                raise ColabError("Colab bootstrap did not report a trycloudflare.com tunnel hostname.")
            clear_known_host(tunnel_hostname)
            upsert_ssh_block(
                name,
                format_cloudflared_ssh_block(
                    name=name,
                    tunnel_hostname=tunnel_hostname,
                    identity_file=identity_file,
                ),
            )
            status(f"Waiting for DNS propagation of '{tunnel_hostname}'...")
            wait_for_dns(tunnel_hostname, timeout=30.0, extra_delay=1.0)
            status(f"Verifying SSH tunnel to '{name}'...")
            ok, err = probe_ssh(name, retries=5, delay=2.0, overall_timeout=45.0)
            if not ok:
                raise ColabError(f"SSH tunnel '{tunnel_hostname}' did not become reachable: {err}")
        elif effective_transport == "tailscale":
            if not ts_hostname:
                raise ColabError("Colab bootstrap did not report a Tailscale hostname.")
            clear_known_host(ts_hostname)
            upsert_ssh_block(
                name,
                format_tailscale_ssh_block(
                    name=name,
                    tailscale_hostname=ts_hostname,
                    identity_file=identity_file,
                ),
            )
            status(f"Verifying Tailscale SSH to '{name}'...")
            ok, err = probe_ssh(name, retries=5, delay=2.0, overall_timeout=45.0)
            if not ok:
                raise ColabError(f"Tailscale SSH '{ts_hostname}' did not become reachable: {err}")
    except BaseException:
        status(f"Rolling back Colab session '{name}' after failure...")
        try:
            _run_colab(["stop", "-s", name], check=False, timeout=30.0)
        except Exception:
            pass
        remove_ssh_block(name)
        unregister_host(name)
        raise

    # Best-effort Rex registration so a transient local Rex issue doesn't kill a healthy GPU box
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
        provider="colab",
        accelerator=accelerator,
        transport=effective_transport,
        ssh_host=name,
        rex_enabled=rex_registered,
        rex_endpoints=rex_endpoints,
        colab_session=name,
        tunnel_hostname=tunnel_hostname,
        tailscale_hostname=ts_hostname,
        rex_tailscale_url=rex_ts_url,
    )


def stop_colab(
    record: BoxRecord,
    *,
    on_status: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Stop a Colab runtime and clean up local SSH + Rex registrations.

    Returns (remote_ok, detail_message).
    """
    status = on_status or (lambda _msg: None)
    session = record.colab_session or record.name
    remote_ok = True
    detail = ""

    if shutil.which("colab"):
        status(f"Stopping Colab session '{session}'...")
        try:
            proc = _run_colab(["stop", "-s", session], check=False, timeout=60.0)
            if proc.returncode != 0:
                out = (proc.stderr or proc.stdout or "").strip()
                # Treat "not found / no active session" as already stopped
                if "not found" not in out.lower() and "no active" not in out.lower():
                    remote_ok = False
                    detail = redact_secrets(out) or f"colab stop exited {proc.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            remote_ok = False
            detail = str(exc)
    else:
        remote_ok = False
        detail = "`colab` CLI not found on PATH; cleaned local entries only"

    if record.tunnel_hostname:
        clear_known_host(record.tunnel_hostname)
    if record.tailscale_hostname:
        clear_known_host(record.tailscale_hostname)
    clear_known_host(f"colab-{record.name}")
    remove_ssh_block(record.name)
    if record.rex_enabled:
        unregister_host(record.name)
    return remote_ok, detail
