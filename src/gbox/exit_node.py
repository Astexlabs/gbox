"""Configure a gbox box as a Tailscale exit node and route local traffic through it."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import textwrap
import urllib.error
import urllib.request
from typing import Any, Callable

from gbox.config import BoxRecord, GboxConfig, redact_secrets, validate_box_name
from gbox.providers.lightning import (
    LightningError,
    _run_lightning,
    resolve_lightning_teamspace,
)

EXIT_NODE_APPROVAL_URL = "https://login.tailscale.com/admin/machines"
CONNECTIVITY_CHECK_URL = "https://1.1.1.1/cdn-cgi/trace"
_AUTH_URL_RE = re.compile(r"https://login\.tailscale\.com/[^\s\"'<>]+")
_SAFE_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,252}$")


class ExitNodeError(RuntimeError):
    """Raised when setting up or switching a Tailscale exit node fails."""


def _validate_ts_key(value: str) -> str:
    cleaned = value.strip() if isinstance(value, str) else ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ExitNodeError("Tailscale auth key contains control characters.")
    return cleaned


def _validate_exit_target(target: str) -> str:
    cleaned = target.strip().rstrip(".")
    if not cleaned or cleaned.startswith("-") or not _SAFE_TARGET_RE.fullmatch(cleaned):
        raise ExitNodeError(f"Invalid Tailscale exit node target: {target!r}")
    return cleaned


def build_exit_node_script(
    *,
    box_name: str,
    tailscale_auth_key: str = "",
) -> str:
    """Return a self-contained Python script that configures Tailscale exit-node mode on a box."""
    safe_name = validate_box_name(box_name)
    safe_key = _validate_ts_key(tailscale_auth_key)
    cfg = {
        "box_name": safe_name,
        "tailscale_auth_key": safe_key,
    }
    cfg_json_literal = json.dumps(json.dumps(cfg))
    return textwrap.dedent(
        f"""\
        import json
        import os
        import re
        import shutil
        import subprocess
        import tempfile
        import time
        from pathlib import Path

        CFG = json.loads({cfg_json_literal})
        _TS_KEY = CFG.pop("tailscale_auth_key", "").strip()
        RUN_DIR = Path(tempfile.mkdtemp(prefix="gbox-exit-"))
        AUTH_URL_RE = re.compile(r"https://login\\.tailscale\\.com/[^\\s\\\"'<>]+")

        def redact(s: str) -> str:
            out = s
            if len(_TS_KEY) >= 8 and _TS_KEY in out:
                out = out.replace(_TS_KEY, "[REDACTED]")
            return re.sub(r"tskey-[A-Za-z0-9_-]+", "tskey-[REDACTED]", out)

        def run_argv(args: list[str], check: bool = True, timeout: float = 180.0) -> subprocess.CompletedProcess:
            res = subprocess.run(args, text=True, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
            if check and res.returncode != 0:
                raise RuntimeError(
                    "Command failed (" + str(res.returncode) + "): "
                    + redact(" ".join(args)) + "\\n"
                    + redact(res.stdout[-800:]) + "\\n"
                    + redact(res.stderr[-800:])
                )
            return res

        def write_secret_file(path: Path, value: str) -> None:
            if path.exists() or path.is_symlink():
                path.unlink()
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(value + "\\n")

        def ensure_tailscale() -> tuple[str, str]:
            ts = shutil.which("tailscale")
            tsd = shutil.which("tailscaled")
            if ts and tsd:
                return ts, tsd
            installer = RUN_DIR / "ts-install.sh"
            try:
                run_argv([
                    "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                    "--connect-timeout", "15", "--max-time", "120",
                    "--retry", "3", "--retry-delay", "2",
                    "https://tailscale.com/install.sh", "-o", str(installer),
                ])
                cmd = ["sh", str(installer)]
                if os.geteuid() != 0 and shutil.which("sudo"):
                    cmd = ["sudo", "-n", *cmd]
                run_argv(cmd, timeout=240.0)
            finally:
                installer.unlink(missing_ok=True)
            ts = shutil.which("tailscale") or "/usr/bin/tailscale"
            tsd = shutil.which("tailscaled") or "/usr/sbin/tailscaled"
            if not (Path(ts).exists() and Path(tsd).exists()):
                raise RuntimeError("Tailscale installation did not provide tailscale/tailscaled.")
            return ts, tsd

        def can_use_kernel_tun() -> bool:
            tun = Path("/dev/net/tun")
            return os.geteuid() == 0 and tun.exists() and os.access(tun, os.R_OK | os.W_OK)

        def socket_alive(ts_bin: str, sock: Path) -> bool:
            if not sock.exists():
                return False
            res = run_argv([ts_bin, f"--socket={{sock}}", "status", "--json"], check=False, timeout=10.0)
            return res.returncode == 0 or bool((res.stdout or "").strip().startswith("{{"))

        try:
            ts_bin, tsd_bin = ensure_tailscale()
            use_tun = can_use_kernel_tun()
            mode = "tun" if use_tun else "userspace"
            if use_tun:
                run_argv(["sysctl", "-w", "net.ipv4.ip_forward=1"], check=False, timeout=10.0)
                run_argv(["sysctl", "-w", "net.ipv6.conf.all.forwarding=1"], check=False, timeout=10.0)
                state_dir = Path("/var/lib/tailscale")
                sock_dir = Path("/var/run/tailscale")
            else:
                state_dir = Path.home() / ".local" / "state" / "gbox-tailscale"
                sock_dir = state_dir
            state_dir.mkdir(parents=True, exist_ok=True)
            sock_dir.mkdir(parents=True, exist_ok=True)
            if not use_tun:
                os.chmod(state_dir, 0o700)
            state_file = state_dir / "tailscaled.state"
            sock_file = sock_dir / "tailscaled.sock"
            log_file = state_dir / "tailscaled.log"

            if not socket_alive(ts_bin, sock_file):
                if sock_file.exists():
                    try:
                        sock_file.unlink()
                    except OSError:
                        pass
                tsd_cmd = [
                    tsd_bin,
                    f"--state={{state_file}}",
                    f"--socket={{sock_file}}",
                ]
                if not use_tun:
                    tsd_cmd.insert(1, "--tun=userspace-networking")
                with log_file.open("ab") as lf:
                    subprocess.Popen(
                        tsd_cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=lf,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                        close_fds=True,
                    )
                for _ in range(30):
                    if sock_file.exists():
                        break
                    time.sleep(0.5)
                if not sock_file.exists():
                    raise RuntimeError("tailscaled did not create its socket.")

            up_cmd = [
                ts_bin,
                f"--socket={{sock_file}}",
                "up",
                f"--hostname={{CFG['box_name']}}",
                "--advertise-exit-node",
                "--accept-routes=false",
            ]
            auth_url = ""
            if _TS_KEY:
                key_file = RUN_DIR / "ts-exit.key"
                try:
                    write_secret_file(key_file, _TS_KEY)
                    up_cmd.append(f"--authkey=file:{{key_file}}")
                    run_argv(up_cmd, timeout=60.0)
                finally:
                    key_file.unlink(missing_ok=True)
            else:
                up_cmd.append("--timeout=15s")
                up_res = run_argv(up_cmd, check=False, timeout=30.0)
                combined = (up_res.stdout or "") + "\\n" + (up_res.stderr or "")
                match = AUTH_URL_RE.search(combined)
                if match:
                    auth_url = match.group(0)

            st_res = run_argv([ts_bin, f"--socket={{sock_file}}", "status", "--json"], check=False, timeout=15.0)
            info = {{}}
            if (st_res.stdout or "").strip():
                try:
                    parsed = json.loads(st_res.stdout)
                    if isinstance(parsed, dict):
                        info = parsed
                except ValueError:
                    info = {{}}
            backend_state = str(info.get("BackendState") or "")
            if not auth_url:
                raw_auth = str(info.get("AuthURL") or "").strip()
                if raw_auth and AUTH_URL_RE.fullmatch(raw_auth):
                    auth_url = raw_auth
            self_info = info.get("Self") if isinstance(info.get("Self"), dict) else {{}}
            dns_name = str(self_info.get("DNSName") or "").rstrip(".")
            ips = self_info.get("TailscaleIPs") if isinstance(self_info.get("TailscaleIPs"), list) else []
            ts_ip = str(ips[0]) if ips else ""
            node_name = dns_name or ts_ip or CFG["box_name"]

            print(f"GBOX_EXIT_MODE={{mode}}", flush=True)
            print(f"GBOX_EXIT_STATE={{backend_state}}", flush=True)
            print(f"GBOX_EXIT_NODE={{node_name}}", flush=True)
            if ts_ip:
                print(f"GBOX_EXIT_IP={{ts_ip}}", flush=True)
            if auth_url:
                print(f"GBOX_EXIT_AUTH_URL={{auth_url}}", flush=True)
        finally:
            shutil.rmtree(RUN_DIR, ignore_errors=True)
        """
    )


def _parse_exit_markers(output: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for line in (output or "").splitlines():
        line = line.strip()
        for prefix, key in (
            ("GBOX_EXIT_MODE=", "mode"),
            ("GBOX_EXIT_STATE=", "state"),
            ("GBOX_EXIT_NODE=", "node"),
            ("GBOX_EXIT_IP=", "ip"),
            ("GBOX_EXIT_AUTH_URL=", "auth_url"),
        ):
            if line.startswith(prefix):
                parsed[key] = line[len(prefix) :].strip()
    if "auth_url" in parsed and not _AUTH_URL_RE.fullmatch(parsed["auth_url"]):
        parsed.pop("auth_url", None)
    return parsed


def _run_script_via_ssh(ssh_host: str, script: str) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=15",
                "--",
                ssh_host,
                "python3",
                "-",
            ],
            input=script,
            capture_output=True,
            text=True,
            timeout=300.0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, redact_secrets(str(exc))
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        tail = redact_secrets(out.strip()[-800:])
        return False, f"exit {proc.returncode}: {tail}"
    return True, out


def run_remote_exit_setup(
    record: BoxRecord,
    cfg: GboxConfig,
    *,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Install/start Tailscale in exit-node mode on `record` (via SSH or `lightning studio run`)."""
    status = on_status or (lambda _msg: None)
    script = build_exit_node_script(
        box_name=record.name,
        tailscale_auth_key=cfg.effective_tailscale_auth_key(),
    )
    out = ""
    if record.provider == "lightning":
        ssh_err = ""
        if record.transport != "lightning-cli":
            status(f"Configuring Tailscale exit node on '{record.name}' via SSH...")
            ok, ssh_res = _run_script_via_ssh(record.ssh_host, script)
            if ok:
                out = ssh_res
            else:
                ssh_err = ssh_res
        if not out:
            teamspace = record.lightning_teamspace or resolve_lightning_teamspace(cfg)
            encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
            command = f"python3 -c \"import base64; exec(base64.b64decode('{encoded}'))\""
            status(
                f"Configuring Tailscale exit node on Lightning Studio '{record.name}' via `lightning studio run`..."
            )
            try:
                proc = _run_lightning(
                    ["studio", "run", record.name, command],
                    timeout=300.0,
                    teamspace=teamspace,
                )
            except (LightningError, subprocess.SubprocessError, OSError) as exc:
                detail = redact_secrets(str(exc))
                if ssh_err:
                    raise ExitNodeError(
                        f"Could not configure exit node on '{record.name}'.\n"
                        f"SSH failed: {ssh_err}\n"
                        f"lightning studio run failed: {detail}"
                    ) from exc
                raise ExitNodeError(detail) from exc
            out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    else:
        status(f"Configuring Tailscale exit node on '{record.name}' via SSH...")
        ok, ssh_res = _run_script_via_ssh(record.ssh_host, script)
        if not ok:
            raise ExitNodeError(
                f"Remote Tailscale setup failed on '{record.name}' ({ssh_res})"
            )
        out = ssh_res

    markers = _parse_exit_markers(out)
    if not markers.get("node") and not markers.get("auth_url"):
        tail = redact_secrets(out.strip()[-800:])
        raise ExitNodeError(
            f"Remote Tailscale exit-node setup did not report status on '{record.name}'.\n{tail}"
        )
    return markers


def require_tailscale_binary() -> str:
    binary = shutil.which("tailscale")
    if not binary:
        raise ExitNodeError(
            "`tailscale` CLI not found on PATH. Install Tailscale on this computer first."
        )
    return binary


def local_tailscale_status() -> dict[str, Any]:
    binary = require_tailscale_binary()
    try:
        proc = subprocess.run(
            [binary, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=15.0,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ExitNodeError(f"Could not query local Tailscale status: {exc}") from exc
    if proc.returncode != 0:
        detail = redact_secrets((proc.stderr or proc.stdout or f"exit {proc.returncode}").strip())
        raise ExitNodeError(f"Local `tailscale status --json` failed: {detail}")
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise ExitNodeError("Unexpected output from `tailscale status --json`.") from exc
    if not isinstance(data, dict):
        raise ExitNodeError("Unexpected output from `tailscale status --json`.")
    return data


def find_exit_peer(status_data: dict[str, Any], *candidates: str) -> dict[str, Any] | None:
    peers = status_data.get("Peer")
    if not isinstance(peers, dict):
        return None
    normalized = {c.strip().rstrip(".").lower() for c in candidates if c and c.strip()}
    if not normalized:
        return None
    for peer in peers.values():
        if not isinstance(peer, dict):
            continue
        hostname = str(peer.get("HostName") or "").strip().rstrip(".").lower()
        dns_name = str(peer.get("DNSName") or "").strip().rstrip(".").lower()
        dns_short = dns_name.split(".", 1)[0] if dns_name else ""
        ips = {
            str(ip).strip().lower()
            for ip in (peer.get("TailscaleIPs") or [])
            if isinstance(ip, str)
        }
        if normalized & ({hostname, dns_name, dns_short} | ips):
            return peer
    return None


def set_local_exit_node(target: str) -> None:
    binary = require_tailscale_binary()
    safe_target = _validate_exit_target(target)
    try:
        proc = subprocess.run(
            [
                binary,
                "set",
                f"--exit-node={safe_target}",
                "--exit-node-allow-lan-access",
            ],
            capture_output=True,
            text=True,
            timeout=20.0,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ExitNodeError(f"Could not set local exit node: {exc}") from exc
    if proc.returncode != 0:
        detail = redact_secrets((proc.stderr or proc.stdout or f"exit {proc.returncode}").strip())
        raise ExitNodeError(f"Could not set local exit node '{safe_target}': {detail}")


def clear_local_exit_node() -> None:
    binary = require_tailscale_binary()
    try:
        proc = subprocess.run(
            [binary, "set", "--exit-node="],
            capture_output=True,
            text=True,
            timeout=20.0,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ExitNodeError(f"Could not clear local exit node: {exc}") from exc
    if proc.returncode != 0:
        detail = redact_secrets((proc.stderr or proc.stdout or f"exit {proc.returncode}").strip())
        raise ExitNodeError(f"Could not clear local exit node: {detail}")


def verify_internet_connectivity(
    *,
    url: str = CONNECTIVITY_CHECK_URL,
    timeout: float = 10.0,
) -> tuple[bool, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "gbox-exit-check"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2048).decode("utf-8", errors="ignore")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)
    for line in body.splitlines():
        if line.startswith("ip="):
            return True, line[3:].strip()
    return True, "ok"


def enable_exit_node(
    record: BoxRecord,
    cfg: GboxConfig,
    *,
    setup_only: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Configure `record` as a Tailscale exit node and switch this computer to use it."""
    status = on_status or (lambda _msg: None)
    remote = run_remote_exit_setup(record, cfg, on_status=status)
    mode = remote.get("mode", "userspace")
    node = remote.get("node") or record.name
    ts_ip = remote.get("ip", "")
    auth_url = remote.get("auth_url", "")
    remote_state = remote.get("state", "")

    if auth_url or remote_state == "NeedsLogin":
        return {
            "status": "needs_login",
            "mode": mode,
            "node": node,
            "auth_url": auth_url,
            "approval_url": EXIT_NODE_APPROVAL_URL,
        }

    if setup_only:
        return {
            "status": "configured",
            "mode": mode,
            "node": node,
            "ip": ts_ip,
            "approval_url": EXIT_NODE_APPROVAL_URL,
        }

    status("Checking Tailscale exit-node approval on this computer...")
    ts_status = local_tailscale_status()
    peer = find_exit_peer(ts_status, record.name, node, ts_ip)
    if peer is None or not peer.get("ExitNodeOption"):
        return {
            "status": "needs_approval",
            "mode": mode,
            "node": node,
            "ip": ts_ip,
            "peer_found": peer is not None,
            "approval_url": EXIT_NODE_APPROVAL_URL,
        }

    target = str(peer.get("HostName") or node or record.name).strip().rstrip(".")
    status(f"Routing this computer through exit node '{target}' (LAN access allowed)...")
    set_local_exit_node(target)

    status("Verifying internet connectivity through exit node...")
    ok, check_detail = verify_internet_connectivity()
    if not ok:
        status("Internet check failed; turning exit node back off...")
        rollback_err = ""
        try:
            clear_local_exit_node()
        except ExitNodeError as exc:
            rollback_err = f" (rollback warning: {exc})"
        raise ExitNodeError(
            f"Internet check failed after switching to exit node '{target}' ({check_detail}); "
            f"reverted local exit node automatically.{rollback_err}\n"
            f"Check that '{target}' is online and approved as an exit node at {EXIT_NODE_APPROVAL_URL}."
        )

    return {
        "status": "active",
        "mode": mode,
        "node": target,
        "ip": ts_ip,
        "exit_ip": check_detail,
    }


def get_exit_node_status(boxes: dict[str, BoxRecord]) -> dict[str, Any]:
    """Read local Tailscale exit-node status and list known gbox peers."""
    data = local_tailscale_status()
    peers = data.get("Peer") if isinstance(data.get("Peer"), dict) else {}

    active_node = ""
    active_online: bool | None = None
    active_ips: list[str] = []
    exit_status = data.get("ExitNodeStatus")
    if isinstance(exit_status, dict):
        active_id = str(exit_status.get("ID") or "")
        active_online = bool(exit_status.get("Online"))
        active_ips = [str(ip) for ip in (exit_status.get("TailscaleIPs") or []) if isinstance(ip, str)]
        for peer in peers.values():
            if isinstance(peer, dict) and str(peer.get("ID") or "") == active_id:
                active_node = str(peer.get("HostName") or peer.get("DNSName") or "").rstrip(".")
                break
        if not active_node and active_ips:
            active_node = active_ips[0]

    if not active_node:
        for peer in peers.values():
            if isinstance(peer, dict) and peer.get("ExitNode") is True:
                active_node = str(peer.get("HostName") or peer.get("DNSName") or "").rstrip(".")
                active_online = bool(peer.get("Online"))
                active_ips = [str(ip) for ip in (peer.get("TailscaleIPs") or []) if isinstance(ip, str)]
                break

    managed: list[dict[str, Any]] = []
    for name, rec in boxes.items():
        peer = find_exit_peer(data, name, rec.tailscale_hostname)
        if peer is None:
            continue
        managed.append(
            {
                "name": name,
                "provider": rec.provider,
                "online": bool(peer.get("Online")),
                "approved": bool(peer.get("ExitNodeOption")),
                "active": bool(peer.get("ExitNode")),
                "dns_name": str(peer.get("DNSName") or "").rstrip("."),
            }
        )

    return {
        "backend_state": str(data.get("BackendState") or "unknown"),
        "active_node": active_node,
        "active_online": active_online,
        "active_ips": active_ips,
        "managed_peers": managed,
    }
