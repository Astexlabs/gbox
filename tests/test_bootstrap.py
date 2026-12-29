"""Tests for generated Colab & Kaggle remote bootstrap scripts."""

import json

from gbox.bootstrap import build_colab_bootstrap_script, build_kaggle_bootstrap_script
from gbox.providers.kaggle import parse_kaggle_log_markers, resolve_kaggle_accelerator


def _extract_and_eval_cfg(script: str) -> dict:
    for line in script.splitlines():
        if line.startswith("CFG = "):
            ns: dict = {"json": json}
            exec(line, ns)
            return ns["CFG"]
    raise AssertionError("CFG assignment not found in script")


def test_colab_bootstrap_script_compiles_and_parses_cfg() -> None:
    script = build_colab_bootstrap_script(
        box_name="colab-t4-1234",
        ssh_pubkey="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB user@host",
        setup_sshd_tunnel="cloudflared",
        install_rex=True,
        rex_channel="preview",
        tailscale_hostname="colab-t4-rex",
    )
    compile(script, "<colab_bootstrap>", "exec")
    cfg = _extract_and_eval_cfg(script)
    assert cfg["install_rex"] is True
    assert cfg["setup_sshd_tunnel"] == "cloudflared"
    assert "GBOX_TS_AUTHKEY" in script
    assert "GBOX_READY_REX=" in script


def test_kaggle_bootstrap_script_compiles_and_parses_cfg() -> None:
    cf_script = build_kaggle_bootstrap_script(
        box_name="kag-t4-1234",
        ssh_pubkey="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB user@host",
        transport="cloudflared",
        install_rex=True,
        idle_mins=30,
    )
    compile(cf_script, "<kaggle_cf>", "exec")
    cfg = _extract_and_eval_cfg(cf_script)
    assert cfg["install_rex"] is True
    assert cfg["transport"] == "cloudflared"
    assert cfg["idle_seconds"] == 1800
    assert "is_box_active" in cf_script
    assert "GBOX_READY_SSH_CF=" in cf_script
    assert "GBOX_READY_ALL=1" in cf_script

    ts_script = build_kaggle_bootstrap_script(
        box_name="kag-t4-5678",
        ssh_pubkey="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB user@host",
        transport="tailscale",
        install_rex=True,
        tailscale_auth_key="tskey-auth-fake",
    )
    compile(ts_script, "<kaggle_ts>", "exec")
    cfg_ts = _extract_and_eval_cfg(ts_script)
    assert cfg_ts["transport"] == "tailscale"
    assert "--tailscale-auth-key-file" in ts_script


def test_kaggle_log_marker_parsing() -> None:
    sample_logs = r"""
    {"stream_name":"stdout","time":12.1,"data":"[gbox] sshd started on :22\n"}
    {"stream_name":"stdout","time":15.2,"data":"GBOX_READY_SSH_CF=orange-lion-1234.trycloudflare.com\n"}
    {"stream_name":"stdout","time":20.5,"data":"GBOX_READY_REX=ssh\n"}
    {"stream_name":"stdout","time":20.6,"data":"GBOX_READY_ALL=1\n"}
    """
    markers = parse_kaggle_log_markers(sample_logs)
    assert markers["GBOX_READY_SSH_CF"] == "orange-lion-1234.trycloudflare.com"
    assert markers["GBOX_READY_REX"] == "ssh"
    assert markers["GBOX_READY_ALL"] == "1"


def test_kaggle_accelerator_mapping() -> None:
    assert resolve_kaggle_accelerator("T4", None) == (
        "NvidiaTeslaT4",
        True,
        False,
        "T4",
    )
    assert resolve_kaggle_accelerator("P100", None) == (
        "NvidiaTeslaP100",
        True,
        False,
        "P100",
    )
    assert resolve_kaggle_accelerator(None, "v5e8") == (
        "TpuV5E8",
        False,
        True,
        "TpuV5E8",
    )
    assert resolve_kaggle_accelerator("CPU", None) == (None, False, False, "CPU")


def test_lightning_bootstrap_compiles_with_path_and_rex_reuse() -> None:
    from gbox.bootstrap import build_lightning_bootstrap_script

    script = build_lightning_bootstrap_script(
        box_name="lit-vcpu-1",
        install_rex=True,
        rex_channel="preview",
        reuse_running_rex=True,
    )
    compile(script, "<lightning_bootstrap>", "exec")
    cfg = _extract_and_eval_cfg(script)
    assert cfg["reuse_running_rex"] is True
    assert "ensure_local_bin_path" in script
    assert ".local/bin" in script
    assert "--connect-timeout" in script
    assert "--max-time" in script


def test_kaggle_bootstrap_includes_daemon_watchdog_and_curl_timeouts() -> None:
    script = build_kaggle_bootstrap_script(
        box_name="kag-watch-1",
        ssh_pubkey="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB user@host",
        transport="cloudflared",
        install_rex=True,
    )
    compile(script, "<kaggle_watchdog>", "exec")
    assert "ensure_daemons" in script
    assert "all(p.poll() is not None for p in CHILDREN)" in script
    assert "--connect-timeout" in script
    assert "--max-time" in script
