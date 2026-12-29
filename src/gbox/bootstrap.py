"""Remote bootstrap scripts executed on spawned Colab, Kaggle, and Lightning AI boxes."""

from __future__ import annotations

import json
import re
import textwrap

from gbox.config import validate_box_name, validate_rex_channel
from gbox.ssh_config import ALLOWED_HOST_KEY_TYPES, _BASE64_KEY_RE

_NTFY_TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_TS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _validate_ssh_pubkey(ssh_pubkey: str) -> str:
    if not isinstance(ssh_pubkey, str):
        raise ValueError("ssh_pubkey must be a string.")
    cleaned = ssh_pubkey.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("ssh_pubkey must be a non-empty single-line public key without control characters.")
    parts = cleaned.split()
    if len(parts) < 2:
        raise ValueError("ssh_pubkey must contain key type and base64 key data.")
    key_type, key_b64 = parts[0], parts[1]
    if key_type not in ALLOWED_HOST_KEY_TYPES:
        raise ValueError(f"ssh_pubkey must start with an allowed OpenSSH key type (got {key_type!r}).")
    if not _BASE64_KEY_RE.fullmatch(key_b64) or len(key_b64) % 4 != 0:
        raise ValueError("ssh_pubkey contains invalid base64 key data.")
    return cleaned


def _validate_ts_auth_key(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("tailscale_auth_key must be a string.")
    cleaned = value.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("tailscale_auth_key contains control characters.")
    return cleaned


def _validate_ts_label(label: str) -> str:
    cleaned = label.strip().lower()
    if not _TS_LABEL_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Tailscale hostname label: {label!r}")
    return cleaned


def build_lightning_bootstrap_script(
    *,
    box_name: str,
    install_rex: bool = True,
    rex_channel: str = "preview",
    reuse_running_rex: bool = False,
) -> str:
    """Generate a script run inside a Lightning AI Studio to ensure PATH, install, and start Rex."""
    safe_name = validate_box_name(box_name)
    safe_channel = validate_rex_channel(rex_channel)
    cfg = {
        "box_name": safe_name,
        "install_rex": install_rex,
        "rex_channel": safe_channel,
        "reuse_running_rex": reuse_running_rex,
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
        RUN_DIR = Path(tempfile.mkdtemp(prefix="gbox-"))

        def redact(s: str) -> str:
            return re.sub(r"tskey-[A-Za-z0-9_-]+", "tskey-[REDACTED]", s)

        def run_argv(args: list[str], check: bool = True, timeout: float = 180.0) -> subprocess.CompletedProcess:
            res = subprocess.run(args, text=True, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
            if check and res.returncode != 0:
                raise RuntimeError("Command failed (" + str(res.returncode) + "): " + redact(" ".join(args)) + " " + redact(res.stdout[-800:]) + " " + redact(res.stderr[-800:]))
            return res

        def ensure_local_bin_path() -> None:
            local_bin = Path.home() / ".local" / "bin"
            local_bin.mkdir(parents=True, exist_ok=True)
            export_line = 'export PATH="$HOME/.local/bin:$PATH"'
            for rc_name in (".bashrc", ".profile"):
                rc = Path.home() / rc_name
                try:
                    existing = rc.read_text(encoding="utf-8") if rc.exists() else ""
                    if ".local/bin" not in existing:
                        with rc.open("a", encoding="utf-8") as f:
                            if existing and not existing.endswith("\\n"):
                                f.write("\\n")
                            f.write(export_line + "\\n")
                except OSError:
                    pass

        def install_rex_binary() -> str:
            local_bin = Path.home() / ".local" / "bin" / "rex"
            existing = shutil.which("rex")
            if existing:
                return existing
            if local_bin.exists():
                return str(local_bin)
            installer = RUN_DIR / "rex-install.sh"
            try:
                run_argv([
                    "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                    "--connect-timeout", "15", "--max-time", "120",
                    "--retry", "3", "--retry-delay", "2",
                    "https://pkgs.superlogical.com/rex/install.sh",
                    "-o", str(installer),
                ])
                run_argv(["sh", str(installer), "--channel", CFG["rex_channel"], "--user"], timeout=240.0)
            finally:
                installer.unlink(missing_ok=True)
            if local_bin.exists():
                return str(local_bin)
            found = shutil.which("rex")
            if found:
                return found
            raise RuntimeError("Rex binary was not installed.")

        def start_rex(rex_bin: str) -> None:
            if CFG.get("reuse_running_rex"):
                status = run_argv([rex_bin, "server", "status"], check=False, timeout=15.0)
                if status.returncode == 0:
                    print("GBOX_READY_REX=ssh", flush=True)
                    return
            run_argv([rex_bin, "server", "stop", "--discard"], check=False, timeout=30.0)
            res = run_argv([rex_bin, "server", "start", "--restore=false"], timeout=60.0)
            for _ in range(20):
                status = run_argv([rex_bin, "server", "status"], check=False, timeout=15.0)
                if status.returncode == 0:
                    print("GBOX_READY_REX=ssh", flush=True)
                    return
                time.sleep(0.5)
            raise RuntimeError(redact(res.stderr or res.stdout or "rex server did not start"))

        try:
            ensure_local_bin_path()
            if CFG["install_rex"]:
                rex_bin = install_rex_binary()
                start_rex(rex_bin)
            print("GBOX_READY_ALL=1", flush=True)
        finally:
            shutil.rmtree(RUN_DIR, ignore_errors=True)
        """
    )


def build_colab_bootstrap_script(
    *,
    box_name: str,
    ssh_pubkey: str,
    setup_sshd_tunnel: str | None = None,  # None | "cloudflared" | "tailscale"
    install_rex: bool = True,
    rex_channel: str = "preview",
    tailscale_hostname: str | None = None,
    tailscale_auth_key: str = "",
) -> str:
    """Generate a Python script run via `colab exec` to bootstrap Rex and (optionally) sshd + tunnel."""
    safe_name = validate_box_name(box_name)
    safe_channel = validate_rex_channel(rex_channel)
    safe_pubkey = _validate_ssh_pubkey(ssh_pubkey)
    safe_ts_host = _validate_ts_label(tailscale_hostname) if tailscale_hostname else ""
    safe_ts_key = _validate_ts_auth_key(tailscale_auth_key)
    cfg = {
        "box_name": safe_name,
        "ssh_pubkey": safe_pubkey,
        "setup_sshd_tunnel": setup_sshd_tunnel or "",
        "install_rex": install_rex,
        "rex_channel": safe_channel,
        "tailscale_hostname": safe_ts_host,
        "tailscale_auth_key": safe_ts_key,
    }
    cfg_json_literal = json.dumps(json.dumps(cfg))
    return textwrap.dedent(
        f"""\
        import json
        import os
        import re
        import shlex
        import shutil
        import subprocess
        import tempfile
        import time
        from pathlib import Path

        CFG = json.loads({cfg_json_literal})
        _TS_KEY = CFG.pop("tailscale_auth_key", "").strip() or os.environ.get("GBOX_TS_AUTHKEY", "").strip()
        RUN_DIR = Path("/run/gbox")
        if RUN_DIR.is_symlink():
            raise RuntimeError("/run/gbox must not be a symlink.")
        RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(RUN_DIR, 0o700)

        def redact(s: str) -> str:
            out = s
            if len(_TS_KEY) >= 8 and _TS_KEY in out:
                out = out.replace(_TS_KEY, "[REDACTED]")
            return re.sub(r"tskey-[A-Za-z0-9_-]+", "tskey-[REDACTED]", out)

        def run_argv(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
            res = subprocess.run(args, text=True, capture_output=True)
            if check and res.returncode != 0:
                raise RuntimeError(
                    f"Command failed ({{res.returncode}}): {{redact(' '.join(args))}}\\n"
                    f"{{redact(res.stdout[-800:])}}\\n{{redact(res.stderr[-800:])}}"
                )
            return res

        def sh(cmd: str, check: bool = True) -> subprocess.CompletedProcess:
            res = subprocess.run(cmd, shell=True, text=True, capture_output=True)
            if check and res.returncode != 0:
                raise RuntimeError(
                    f"Command failed ({{res.returncode}}): {{redact(cmd)}}\\n"
                    f"{{redact(res.stdout[-800:])}}\\n{{redact(res.stderr[-800:])}}"
                )
            return res

        def write_secret_file(path: Path, value: str) -> None:
            if path.exists() or path.is_symlink():
                path.unlink()
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(value + "\\n")

        def read_ed25519_host_key() -> str:
            pub = Path("/etc/ssh/ssh_host_ed25519_key.pub")
            if not pub.exists():
                return ""
            parts = pub.read_text(encoding="utf-8").strip().split()
            if len(parts) >= 2 and parts[0] == "ssh-ed25519":
                return f"{{parts[0]}} {{parts[1]}}"
            return ""

        def preserve_gpu_env() -> None:
            env_lines = []
            for key in ("LD_LIBRARY_PATH", "CUDA_HOME", "CUDA_PATH", "NVIDIA_VISIBLE_DEVICES"):
                val = os.environ.get(key)
                if val:
                    env_lines.append(f"export {{key}}={{shlex.quote(val)}}")
            if env_lines:
                body = "\\n".join(env_lines) + "\\n"
                Path("/etc/profile.d/gbox-gpu-env.sh").write_text(body, encoding="utf-8")
                bashrc = Path("/root/.bashrc")
                existing = bashrc.read_text(encoding="utf-8") if bashrc.exists() else ""
                if "gbox-gpu-env.sh" not in existing:
                    with bashrc.open("a", encoding="utf-8") as f:
                        f.write("\\n[ -f /etc/profile.d/gbox-gpu-env.sh ] && . /etc/profile.d/gbox-gpu-env.sh\\n")

        def setup_sshd(listen_addr: str) -> None:
            preserve_gpu_env()
            if not shutil.which("sshd"):
                sh(
                    "apt-get -o Acquire::Retries=3 update -qq && "
                    "DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y -qq openssh-server >/dev/null"
                )
            ssh_dir = Path("/root/.ssh")
            ssh_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(ssh_dir, 0o700)
            auth_keys = ssh_dir / "authorized_keys"
            write_secret_file(auth_keys, CFG["ssh_pubkey"])

            sshd_conf = Path("/etc/ssh/sshd_config.gbox")
            sshd_conf.parent.mkdir(parents=True, exist_ok=True)
            sshd_conf.write_text(
                f"Port 22\\n"
                f"ListenAddress {{listen_addr}}\\n"
                "HostKey /etc/ssh/ssh_host_ed25519_key\\n"
                "HostKey /etc/ssh/ssh_host_rsa_key\\n"
                "AllowUsers root\\n"
                "PermitRootLogin prohibit-password\\n"
                "PubkeyAuthentication yes\\n"
                "AuthorizedKeysFile /root/.ssh/authorized_keys\\n"
                "PasswordAuthentication no\\n"
                "MaxAuthTries 3\\n"
                "AllowTcpForwarding yes\\n"
                "GatewayPorts no\\n"
                "PermitTunnel no\\n"
                "X11Forwarding no\\n"
                "ClientAliveInterval 30\\n"
                "ClientAliveCountMax 6\\n"
                "Subsystem sftp internal-sftp\\n",
                encoding="utf-8",
            )
            Path("/run/sshd").mkdir(parents=True, exist_ok=True)
            run_argv(["ssh-keygen", "-A"], check=False)
            sh("pkill -f 'sshd_config.gbox' || true", check=False)
            run_argv(["/usr/sbin/sshd", "-f", "/etc/ssh/sshd_config.gbox"])

        def setup_cloudflared() -> str:
            cf_bin = Path("/usr/local/bin/cloudflared")
            if not cf_bin.exists():
                cf_bin.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=cf_bin.parent, prefix=".cloudflared.", delete=False) as tf:
                    cf_tmp = Path(tf.name)
                try:
                    run_argv([
                        "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                        "--connect-timeout", "15", "--max-time", "120",
                        "--retry", "3", "--retry-delay", "2",
                        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
                        "-o", str(cf_tmp),
                    ])
                    os.chmod(cf_tmp, 0o755)
                    os.replace(cf_tmp, cf_bin)
                finally:
                    cf_tmp.unlink(missing_ok=True)
            sh("pkill -f 'cloudflared tunnel' || true", check=False)
            log_path = RUN_DIR / "cloudflared.log"
            if log_path.exists():
                log_path.unlink()
            with log_path.open("w", encoding="utf-8") as log_file:
                subprocess.Popen(
                    [
                        str(cf_bin),
                        "tunnel",
                        "--no-autoupdate",
                        "--url",
                        "ssh://127.0.0.1:22",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                )
            deadline = time.time() + 60
            hostname = ""
            registered = False
            while time.time() < deadline:
                if log_path.exists():
                    text = log_path.read_text(encoding="utf-8", errors="ignore")
                    if not hostname:
                        m = re.search(r"https://([a-zA-Z0-9-]+\\.trycloudflare\\.com)", text)
                        if m:
                            hostname = m.group(1)
                    if hostname and "Registered tunnel connection" in text:
                        registered = True
                        break
                time.sleep(0.5)
            if not hostname:
                tail = redact(log_path.read_text(encoding="utf-8", errors="ignore")[-800:]) if log_path.exists() else ""
                raise RuntimeError(f"Failed to obtain trycloudflare.com tunnel hostname.\\n{{tail}}")
            if not registered:
                time.sleep(2)
            host_key = read_ed25519_host_key()
            if host_key:
                print(f"GBOX_READY_SSH_HOSTKEY={{host_key.replace(' ', ':')}}", flush=True)
            print(f"GBOX_READY_SSH_CF={{hostname}}", flush=True)
            return hostname

        def setup_tailscale_ssh(ts_key: str) -> str:
            if not shutil.which("tailscale"):
                installer = RUN_DIR / "ts-install.sh"
                try:
                    run_argv([
                        "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                        "--connect-timeout", "15", "--max-time", "120",
                        "--retry", "3", "--retry-delay", "2",
                        "https://tailscale.com/install.sh", "-o", str(installer),
                    ])
                    run_argv(["sh", str(installer)])
                finally:
                    installer.unlink(missing_ok=True)
            Path("/var/run/tailscale").mkdir(parents=True, exist_ok=True)
            Path("/var/lib/tailscale").mkdir(parents=True, exist_ok=True)
            sh("pkill -x tailscaled || true", check=False)
            subprocess.Popen(
                [
                    "tailscaled",
                    "--tun=userspace-networking",
                    "--state=/var/lib/tailscale/tailscaled.state",
                    "--socket=/var/run/tailscale/tailscaled.sock",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            for _ in range(30):
                if Path("/var/run/tailscale/tailscaled.sock").exists():
                    break
                time.sleep(0.5)
            ts_key_file = RUN_DIR / "ts-ssh.key"
            try:
                write_secret_file(ts_key_file, ts_key)
                run_argv([
                    "tailscale",
                    "--socket=/var/run/tailscale/tailscaled.sock",
                    "up",
                    f"--authkey=file:{{ts_key_file}}",
                    f"--hostname={{CFG['box_name']}}",
                    "--ssh",
                    "--accept-routes=false",
                ])
            finally:
                ts_key_file.unlink(missing_ok=True)
            st = run_argv(["tailscale", "--socket=/var/run/tailscale/tailscaled.sock", "status", "--json"])
            info = json.loads(st.stdout)
            dns_name = info.get("Self", {{}}).get("DNSName", "").rstrip(".") or CFG["box_name"]
            print(f"GBOX_READY_SSH_TS={{dns_name}}", flush=True)
            return dns_name

        def install_rex_binary() -> None:
            if shutil.which("rex"):
                return
            installer = RUN_DIR / "rex-install.sh"
            try:
                run_argv([
                    "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                    "--retry", "3", "--retry-delay", "2",
                    "https://pkgs.superlogical.com/rex/install.sh",
                    "-o", str(installer),
                ])
                run_argv(["sh", str(installer), "--channel", CFG["rex_channel"], "--tarball"])
            finally:
                installer.unlink(missing_ok=True)

        ts_key = _TS_KEY

        if CFG["setup_sshd_tunnel"] == "cloudflared":
            setup_sshd("127.0.0.1")
            setup_cloudflared()
        elif CFG["setup_sshd_tunnel"] == "tailscale" and ts_key:
            setup_sshd("0.0.0.0")
            setup_tailscale_ssh(ts_key)

        if CFG["install_rex"]:
            install_rex_binary()
            run_argv(["rex", "server", "stop", "--discard"], check=False)

            ts_host = CFG["tailscale_hostname"].strip()
            start_cmd = ["rex", "server", "start", "--restore=false"]
            key_path = RUN_DIR / "rex-ts.key"

            try:
                if ts_key and ts_host:
                    write_secret_file(key_path, ts_key)
                    start_cmd.extend([
                        "--tailscale",
                        "--tailscale-hostname", ts_host,
                        "--tailscale-auth-key-file", str(key_path),
                    ])

                run_argv(start_cmd)

                ts_url = ""
                if ts_key and ts_host:
                    for _ in range(30):
                        st = run_argv(["rex", "server", "status"], check=False)
                        m = re.search(r"(https://[a-zA-Z0-9.-]+\\.ts\\.net)", st.stdout)
                        if m:
                            ts_url = m.group(1)
                            break
                        time.sleep(1)

                print(f"GBOX_READY_REX={{ts_url or 'ssh'}}", flush=True)
            finally:
                key_path.unlink(missing_ok=True)

        print("GBOX_READY_ALL=1", flush=True)
        """
    )


def build_kaggle_bootstrap_script(
    *,
    box_name: str,
    ssh_pubkey: str,
    transport: str,  # "cloudflared" | "tailscale"
    install_rex: bool = True,
    rex_channel: str = "preview",
    tailscale_auth_key: str = "",
    ntfy_topic: str = "",
    hmac_secret: str = "",
    max_hours: float = 8.0,
    idle_mins: int = 30,
) -> str:
    """Generate the self-contained Python script pushed as a private Kaggle kernel."""
    safe_name = validate_box_name(box_name)
    safe_channel = validate_rex_channel(rex_channel)
    safe_pubkey = _validate_ssh_pubkey(ssh_pubkey)
    safe_ts_key = _validate_ts_auth_key(tailscale_auth_key)
    safe_topic = ntfy_topic.strip()
    if safe_topic and not _NTFY_TOPIC_RE.fullmatch(safe_topic):
        raise ValueError(f"Invalid ntfy topic: {ntfy_topic!r}")
    cfg = {
        "box_name": safe_name,
        "ssh_pubkey": safe_pubkey,
        "transport": transport,
        "install_rex": install_rex,
        "rex_channel": safe_channel,
        "tailscale_auth_key": safe_ts_key,
        "ntfy_topic": safe_topic,
        "hmac_secret": hmac_secret.strip(),
        "max_seconds": int(max_hours * 3600),
        "idle_seconds": max(0, int(idle_mins * 60)),
    }
    cfg_json_literal = json.dumps(json.dumps(cfg))
    return textwrap.dedent(
        f"""\
        import hashlib
        import hmac
        import json
        import os
        import re
        import shlex
        import shutil
        import subprocess
        import tempfile
        import time
        import urllib.error
        import urllib.request
        from pathlib import Path

        CFG = json.loads({cfg_json_literal})
        _SECRETS = [v for v in (CFG.get("tailscale_auth_key", ""), CFG.get("hmac_secret", "")) if isinstance(v, str) and len(v) >= 8]
        RUN_DIR = Path("/run/gbox")
        if RUN_DIR.is_symlink():
            raise RuntimeError("/run/gbox must not be a symlink.")
        RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(RUN_DIR, 0o700)
        STOP_FILES = [RUN_DIR / "stop", Path("/tmp/.gbox_stop")]
        KEEPALIVE_FILES = [RUN_DIR / "keepalive", Path("/tmp/.gbox_keepalive")]
        CHILDREN: list[subprocess.Popen] = []

        class _RejectRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                raise urllib.error.URLError("Refusing redirect on ntfy publish.")

        _NTFY_OPENER = urllib.request.build_opener(_RejectRedirects())

        def redact(s: str) -> str:
            out = s
            for secret in _SECRETS:
                if secret in out:
                    out = out.replace(secret, "[REDACTED]")
            return re.sub(r"tskey-[A-Za-z0-9_-]+", "tskey-[REDACTED]", out)

        def log(msg: str) -> None:
            print(redact(msg), flush=True)

        def run_argv(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
            res = subprocess.run(args, text=True, capture_output=True)
            if check and res.returncode != 0:
                log(f"[gbox] CMD FAILED: {{' '.join(args)}}")
                if res.stdout:
                    log(res.stdout[-800:])
                if res.stderr:
                    log(res.stderr[-800:])
                raise RuntimeError(f"Command failed ({{res.returncode}}): {{redact(' '.join(args))}}")
            return res

        def sh(cmd: str, check: bool = True) -> subprocess.CompletedProcess:
            res = subprocess.run(cmd, shell=True, text=True, capture_output=True)
            if check and res.returncode != 0:
                log(f"[gbox] CMD FAILED: {{cmd}}")
                if res.stdout:
                    log(res.stdout[-800:])
                if res.stderr:
                    log(res.stderr[-800:])
                raise RuntimeError(f"Command failed ({{res.returncode}}): {{redact(cmd)}}")
            return res

        def write_secret_file(path: Path, value: str) -> None:
            if path.exists() or path.is_symlink():
                path.unlink()
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(value + "\\n")

        def preserve_gpu_env() -> None:
            env_lines = []
            for key in ("LD_LIBRARY_PATH", "CUDA_HOME", "CUDA_PATH", "NVIDIA_VISIBLE_DEVICES"):
                val = os.environ.get(key)
                if val:
                    env_lines.append(f"export {{key}}={{shlex.quote(val)}}")
            if env_lines:
                body = "\\n".join(env_lines) + "\\n"
                Path("/etc/profile.d/gbox-gpu-env.sh").write_text(body, encoding="utf-8")
                bashrc = Path("/root/.bashrc")
                existing = bashrc.read_text(encoding="utf-8") if bashrc.exists() else ""
                if "gbox-gpu-env.sh" not in existing:
                    with bashrc.open("a", encoding="utf-8") as f:
                        f.write("\\n[ -f /etc/profile.d/gbox-gpu-env.sh ] && . /etc/profile.d/gbox-gpu-env.sh\\n")

        def read_ed25519_host_key() -> str:
            pub = Path("/etc/ssh/ssh_host_ed25519_key.pub")
            if not pub.exists():
                return ""
            parts = pub.read_text(encoding="utf-8").strip().split()
            if len(parts) >= 2 and parts[0] == "ssh-ed25519":
                return f"{{parts[0]}} {{parts[1]}}"
            return ""

        def setup_sshd(listen_addr: str) -> None:
            preserve_gpu_env()
            if not shutil.which("sshd"):
                log("[gbox] Installing openssh-server...")
                sh(
                    "apt-get -o Acquire::Retries=3 update -qq && "
                    "DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y -qq openssh-server >/dev/null"
                )
            ssh_dir = Path("/root/.ssh")
            ssh_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(ssh_dir, 0o700)
            auth_keys = ssh_dir / "authorized_keys"
            write_secret_file(auth_keys, CFG["ssh_pubkey"])

            sshd_conf = Path("/etc/ssh/sshd_config.gbox")
            sshd_conf.parent.mkdir(parents=True, exist_ok=True)
            sshd_conf.write_text(
                f"Port 22\\n"
                f"ListenAddress {{listen_addr}}\\n"
                "HostKey /etc/ssh/ssh_host_ed25519_key\\n"
                "HostKey /etc/ssh/ssh_host_rsa_key\\n"
                "AllowUsers root\\n"
                "PermitRootLogin prohibit-password\\n"
                "PubkeyAuthentication yes\\n"
                "AuthorizedKeysFile /root/.ssh/authorized_keys\\n"
                "PasswordAuthentication no\\n"
                "MaxAuthTries 3\\n"
                "AllowTcpForwarding yes\\n"
                "GatewayPorts no\\n"
                "PermitTunnel no\\n"
                "X11Forwarding no\\n"
                "ClientAliveInterval 30\\n"
                "ClientAliveCountMax 6\\n"
                "Subsystem sftp internal-sftp\\n",
                encoding="utf-8",
            )
            Path("/run/sshd").mkdir(parents=True, exist_ok=True)
            run_argv(["ssh-keygen", "-A"], check=False)
            run_argv(["/usr/sbin/sshd", "-f", "/etc/ssh/sshd_config.gbox"])
            log(f"[gbox] sshd started on {{listen_addr}}:22")

        def setup_rex() -> str:
            if not CFG["install_rex"]:
                return ""
            if not shutil.which("rex"):
                log(f"[gbox] Installing Superlogical Rex (channel={{CFG['rex_channel']}})...")
                installer = RUN_DIR / "rex-install.sh"
                try:
                    run_argv([
                        "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                        "--connect-timeout", "15", "--max-time", "120",
                        "--retry", "3", "--retry-delay", "2",
                        "https://pkgs.superlogical.com/rex/install.sh",
                        "-o", str(installer),
                    ])
                    run_argv(["sh", str(installer), "--channel", CFG["rex_channel"], "--tarball"])
                finally:
                    installer.unlink(missing_ok=True)

            run_argv(["rex", "server", "stop", "--discard"], check=False)
            start_cmd = ["rex", "server", "start", "--restore=false"]
            key_path = RUN_DIR / "rex-ts.key"
            use_ts = CFG["transport"] == "tailscale" and bool(CFG["tailscale_auth_key"])
            rex_ts_host = f"{{CFG['box_name']}}-rex"

            try:
                if use_ts:
                    write_secret_file(key_path, CFG["tailscale_auth_key"])
                    start_cmd.extend([
                        "--tailscale",
                        "--tailscale-hostname", rex_ts_host,
                        "--tailscale-auth-key-file", str(key_path),
                    ])
                res = subprocess.run(start_cmd, text=True, capture_output=True)
                if res.returncode != 0:
                    log(f"[gbox] Rex start warning: {{res.stderr or res.stdout}}")
                    return ""

                ts_url = ""
                if use_ts:
                    for _ in range(30):
                        st = run_argv(["rex", "server", "status"], check=False)
                        m = re.search(r"(https://[a-zA-Z0-9.-]+\\.ts\\.net)", st.stdout)
                        if m:
                            ts_url = m.group(1)
                            break
                        time.sleep(1)

                marker = ts_url or "ssh"
                log(f"GBOX_READY_REX={{marker}}")
                return marker
            finally:
                key_path.unlink(missing_ok=True)

        def setup_cloudflared() -> tuple[str, str]:
            cf_bin = Path("/usr/local/bin/cloudflared")
            if not cf_bin.exists():
                log("[gbox] Installing cloudflared...")
                cf_bin.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=cf_bin.parent, prefix=".cloudflared.", delete=False) as tf:
                    cf_tmp = Path(tf.name)
                try:
                    run_argv([
                        "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                        "--connect-timeout", "15", "--max-time", "120",
                        "--retry", "3", "--retry-delay", "2",
                        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
                        "-o", str(cf_tmp),
                    ])
                    os.chmod(cf_tmp, 0o755)
                    os.replace(cf_tmp, cf_bin)
                finally:
                    cf_tmp.unlink(missing_ok=True)
            log("[gbox] Starting Cloudflare quick tunnel for ssh://127.0.0.1:22...")
            log_path = RUN_DIR / "cloudflared.log"
            with log_path.open("w", encoding="utf-8") as log_file:
                proc = subprocess.Popen(
                    [
                        str(cf_bin),
                        "tunnel",
                        "--no-autoupdate",
                        "--url",
                        "ssh://127.0.0.1:22",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                )
            CHILDREN.append(proc)
            deadline = time.time() + 60
            hostname = ""
            registered = False
            while time.time() < deadline:
                if log_path.exists():
                    text = log_path.read_text(encoding="utf-8", errors="ignore")
                    if not hostname:
                        m = re.search(r"https://([a-zA-Z0-9-]+\\.trycloudflare\\.com)", text)
                        if m:
                            hostname = m.group(1)
                    if hostname and "Registered tunnel connection" in text:
                        registered = True
                        break
                if proc.poll() is not None:
                    break
                time.sleep(0.5)
            if not hostname:
                raise RuntimeError("Failed to obtain trycloudflare.com tunnel hostname.")
            if not registered:
                time.sleep(2)
            host_key = read_ed25519_host_key()
            if host_key:
                log(f"GBOX_READY_SSH_HOSTKEY={{host_key.replace(' ', ':')}}")
            log(f"GBOX_READY_SSH_CF={{hostname}}")
            return hostname, host_key

        def setup_tailscale_ssh() -> str:
            log("[gbox] Installing Tailscale (userspace networking)...")
            if not shutil.which("tailscale"):
                installer = RUN_DIR / "ts-install.sh"
                try:
                    run_argv([
                        "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                        "--connect-timeout", "15", "--max-time", "120",
                        "--retry", "3", "--retry-delay", "2",
                        "https://tailscale.com/install.sh", "-o", str(installer),
                    ])
                    run_argv(["sh", str(installer)])
                finally:
                    installer.unlink(missing_ok=True)
            Path("/var/run/tailscale").mkdir(parents=True, exist_ok=True)
            Path("/var/lib/tailscale").mkdir(parents=True, exist_ok=True)
            ts_proc = subprocess.Popen(
                [
                    "tailscaled",
                    "--tun=userspace-networking",
                    "--state=/var/lib/tailscale/tailscaled.state",
                    "--socket=/var/run/tailscale/tailscaled.sock",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            CHILDREN.append(ts_proc)
            for _ in range(30):
                if Path("/var/run/tailscale/tailscaled.sock").exists():
                    break
                time.sleep(0.5)
            ts_key_file = RUN_DIR / "ts-ssh.key"
            try:
                write_secret_file(ts_key_file, CFG["tailscale_auth_key"])
                run_argv([
                    "tailscale",
                    "--socket=/var/run/tailscale/tailscaled.sock",
                    "up",
                    f"--authkey=file:{{ts_key_file}}",
                    f"--hostname={{CFG['box_name']}}",
                    "--ssh",
                    "--accept-routes=false",
                ])
            finally:
                ts_key_file.unlink(missing_ok=True)
            st = run_argv(["tailscale", "--socket=/var/run/tailscale/tailscaled.sock", "status", "--json"])
            info = json.loads(st.stdout)
            dns_name = info.get("Self", {{}}).get("DNSName", "").rstrip(".") or CFG["box_name"]
            log(f"GBOX_READY_SSH_TS={{dns_name}}")
            return dns_name

        def cleanup() -> None:
            log("[gbox] Shutting down services...")
            run_argv(["rex", "server", "stop", "--discard"], check=False)
            for p in CHILDREN:
                try:
                    p.terminate()
                except Exception:
                    pass

        def publish_ready(payload: dict) -> None:
            topic = CFG.get("ntfy_topic", "")
            if not topic:
                return
            secret = CFG.get("hmac_secret", "")
            signed = dict(payload)
            if secret:
                canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
                signed["sig"] = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
            data = json.dumps(signed, allow_nan=False).encode("utf-8")
            req = urllib.request.Request(
                f"https://ntfy.sh/{{topic}}",
                data=data,
                method="POST",
                headers={{"Content-Type": "application/json"}},
            )
            for _ in range(3):
                try:
                    with _NTFY_OPENER.open(req, timeout=10):
                        return
                except Exception:
                    time.sleep(1)

        def is_box_active() -> bool:
            if any(p.exists() for p in KEEPALIVE_FILES):
                return True
            ssh_res = run_argv(["pgrep", "-f", "sshd: .*@"], check=False)
            if ssh_res.returncode == 0 and ssh_res.stdout.strip():
                return True
            if CFG["install_rex"] and shutil.which("rex"):
                rex_res = run_argv(["rex", "client", "ls"], check=False)
                if rex_res.returncode == 0:
                    data_lines = [ln for ln in rex_res.stdout.splitlines()[1:] if ln.strip()]
                    if data_lines:
                        return True
            if shutil.which("nvidia-smi"):
                apps = run_argv(["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"], check=False)
                if apps.returncode == 0 and apps.stdout.strip():
                    return True
                util = run_argv(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"], check=False)
                if util.returncode == 0:
                    for ln in util.stdout.splitlines():
                        try:
                            if int(ln.strip()) > 5:
                                return True
                        except ValueError:
                            pass
            return False

        def ensure_daemons(use_ts: bool, ready: dict) -> None:
            sshd_check = run_argv(["pgrep", "-f", "sshd_config.gbox"], check=False)
            if sshd_check.returncode != 0:
                log("[gbox] sshd exited unexpectedly; restarting...")
                run_argv(["/usr/sbin/sshd", "-f", "/etc/ssh/sshd_config.gbox"], check=False)
            if CFG["install_rex"] and shutil.which("rex"):
                rex_st = run_argv(["rex", "server", "status"], check=False)
                if rex_st.returncode != 0:
                    log("[gbox] Rex server exited unexpectedly; restarting...")
                    rex_marker = setup_rex()
                    if rex_marker:
                        ready["rex"] = rex_marker
                        publish_ready(ready)
            if not use_ts and CHILDREN and all(p.poll() is not None for p in CHILDREN):
                log("[gbox] cloudflared exited unexpectedly; restarting tunnel...")
                try:
                    cf_host, cf_host_key = setup_cloudflared()
                    ready["ssh_cf"] = cf_host
                    if cf_host_key:
                        ready["ssh_host_key"] = cf_host_key
                    publish_ready(ready)
                except Exception as exc:
                    log(f"[gbox] cloudflared restart failed: {{exc}}")

        def main() -> None:
            try:
                use_ts = CFG["transport"] == "tailscale" and bool(CFG["tailscale_auth_key"])
                setup_sshd("0.0.0.0" if use_ts else "127.0.0.1")
                ready: dict = {{"ready": True}}
                if use_ts:
                    ready["ssh_ts"] = setup_tailscale_ssh()
                else:
                    cf_host, cf_host_key = setup_cloudflared()
                    ready["ssh_cf"] = cf_host
                    if cf_host_key:
                        ready["ssh_host_key"] = cf_host_key
                rex_marker = setup_rex()
                if rex_marker:
                    ready["rex"] = rex_marker
                log("GBOX_READY_ALL=1")
                publish_ready(ready)

                start = time.time()
                last_active = start
                last_health = start
                max_sec = CFG["max_seconds"]
                idle_sec = CFG["idle_seconds"]
                while time.time() - start < max_sec:
                    if any(p.exists() for p in STOP_FILES):
                        log("[gbox] Stop signal received. Exiting cleanly.")
                        break
                    now = time.time()
                    if now - last_health >= 30:
                        last_health = now
                        ensure_daemons(use_ts, ready)
                    if idle_sec > 0:
                        if is_box_active():
                            last_active = now
                        elif now - last_active >= idle_sec:
                            log(f"[gbox] Idle for {{idle_sec // 60}}m with no SSH/Rex/GPU activity. Shutting down to save Kaggle quota.")
                            break
                    time.sleep(5)
            finally:
                cleanup()

        if __name__ == "__main__":
            main()
        """
    )
