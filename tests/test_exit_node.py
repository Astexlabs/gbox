"""Tests for the Tailscale exit node feature (`gbox exit up|status|off`)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from gbox import cli, config, exit_node
from gbox.config import BoxRecord, GboxConfig

runner = CliRunner()


def _proc(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_build_exit_node_script_supports_tun_and_userspace_and_redacts_key() -> None:
    script = exit_node.build_exit_node_script(
        box_name="my-box",
        tailscale_auth_key="tskey-auth-secret123456",
    )
    assert "--tun=userspace-networking" in script
    assert "/dev/net/tun" in script
    assert "--advertise-exit-node" in script
    assert "--authkey=file:" in script
    assert "GBOX_EXIT_MODE=" in script
    assert "GBOX_EXIT_AUTH_URL=" in script


def test_run_remote_exit_setup_lightning_falls_back_to_studio_run_when_ssh_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = BoxRecord(
        name="lit-exit",
        provider="lightning",
        accelerator="CPU",
        transport="lightning-cli",
        ssh_host="lit-exit",
        lightning_teamspace="astexlabs-org/gbox",
    )
    calls: list[list[str]] = []

    def fake_run_lightning(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return _proc("GBOX_EXIT_MODE=userspace\nGBOX_EXIT_STATE=Running\nGBOX_EXIT_NODE=lit-exit.ts.net\nGBOX_EXIT_IP=100.64.0.9\n")

    monkeypatch.setattr(exit_node, "_run_lightning", fake_run_lightning)
    markers = exit_node.run_remote_exit_setup(rec, GboxConfig())
    assert calls[0][:3] == ["studio", "run", "lit-exit"]
    assert markers == {
        "mode": "userspace",
        "state": "Running",
        "node": "lit-exit.ts.net",
        "ip": "100.64.0.9",
    }


def test_enable_exit_node_returns_login_url_without_touching_local_tailscale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = BoxRecord(
        name="lit-exit",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="lit-exit",
    )
    monkeypatch.setattr(
        exit_node,
        "run_remote_exit_setup",
        lambda *_a, **_kw: {
            "mode": "userspace",
            "state": "NeedsLogin",
            "node": "lit-exit",
            "auth_url": "https://login.tailscale.com/a/abc123",
        },
    )
    set_mock = Mock()
    monkeypatch.setattr(exit_node, "set_local_exit_node", set_mock)
    res = exit_node.enable_exit_node(rec, GboxConfig())
    assert res["status"] == "needs_login"
    assert res["auth_url"] == "https://login.tailscale.com/a/abc123"
    set_mock.assert_not_called()


def test_enable_exit_node_reports_needs_approval_without_changing_local_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = BoxRecord(
        name="lit-exit",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="lit-exit",
    )
    monkeypatch.setattr(
        exit_node,
        "run_remote_exit_setup",
        lambda *_a, **_kw: {
            "mode": "userspace",
            "state": "Running",
            "node": "lit-exit.tail.ts.net",
            "ip": "100.64.0.5",
        },
    )
    monkeypatch.setattr(
        exit_node,
        "local_tailscale_status",
        lambda: {
            "BackendState": "Running",
            "Peer": {
                "nodekey:1": {
                    "HostName": "lit-exit",
                    "DNSName": "lit-exit.tail.ts.net.",
                    "TailscaleIPs": ["100.64.0.5"],
                    "Online": True,
                    "ExitNodeOption": False,
                }
            },
        },
    )
    set_mock = Mock()
    monkeypatch.setattr(exit_node, "set_local_exit_node", set_mock)
    res = exit_node.enable_exit_node(rec, GboxConfig())
    assert res["status"] == "needs_approval"
    assert res["approval_url"] == exit_node.EXIT_NODE_APPROVAL_URL
    set_mock.assert_not_called()


def test_enable_exit_node_sets_route_and_verifies_internet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = BoxRecord(
        name="lit-exit",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="lit-exit",
    )
    monkeypatch.setattr(
        exit_node,
        "run_remote_exit_setup",
        lambda *_a, **_kw: {
            "mode": "userspace",
            "state": "Running",
            "node": "lit-exit.tail.ts.net",
            "ip": "100.64.0.5",
        },
    )
    monkeypatch.setattr(
        exit_node,
        "local_tailscale_status",
        lambda: {
            "BackendState": "Running",
            "Peer": {
                "nodekey:1": {
                    "HostName": "lit-exit",
                    "DNSName": "lit-exit.tail.ts.net.",
                    "TailscaleIPs": ["100.64.0.5"],
                    "Online": True,
                    "ExitNodeOption": True,
                }
            },
        },
    )
    set_mock = Mock()
    monkeypatch.setattr(exit_node, "set_local_exit_node", set_mock)
    monkeypatch.setattr(exit_node, "verify_internet_connectivity", lambda: (True, "34.1.2.3"))
    res = exit_node.enable_exit_node(rec, GboxConfig())
    assert res["status"] == "active"
    assert res["exit_ip"] == "34.1.2.3"
    set_mock.assert_called_once_with("lit-exit")


def test_enable_exit_node_auto_reverts_when_internet_check_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = BoxRecord(
        name="lit-exit",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="lit-exit",
    )
    monkeypatch.setattr(
        exit_node,
        "run_remote_exit_setup",
        lambda *_a, **_kw: {
            "mode": "userspace",
            "state": "Running",
            "node": "lit-exit",
            "ip": "100.64.0.5",
        },
    )
    monkeypatch.setattr(
        exit_node,
        "local_tailscale_status",
        lambda: {
            "BackendState": "Running",
            "Peer": {
                "nodekey:1": {
                    "HostName": "lit-exit",
                    "Online": True,
                    "ExitNodeOption": True,
                }
            },
        },
    )
    set_mock = Mock()
    clear_mock = Mock()
    monkeypatch.setattr(exit_node, "set_local_exit_node", set_mock)
    monkeypatch.setattr(exit_node, "clear_local_exit_node", clear_mock)
    monkeypatch.setattr(exit_node, "verify_internet_connectivity", lambda: (False, "timed out"))

    with pytest.raises(exit_node.ExitNodeError, match="reverted local exit node automatically"):
        exit_node.enable_exit_node(rec, GboxConfig())
    set_mock.assert_called_once_with("lit-exit")
    clear_mock.assert_called_once()


def test_cli_exit_up_status_off(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    boxes_file = tmp_path / "boxes.json"
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(config, "BOXES_FILE", boxes_file)
    monkeypatch.setattr(config, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cli, "CONFIG_FILE", cfg_file)
    config.upsert_box(
        BoxRecord(
            name="my-exit",
            provider="lightning",
            accelerator="CPU",
            transport="lightning",
            ssh_host="my-exit",
        ),
        boxes_file=boxes_file,
    )
    monkeypatch.setattr(cli, "load_boxes", lambda: config.load_boxes(boxes_file))
    monkeypatch.setattr(cli, "load_config", lambda: config.load_config(cfg_file))

    monkeypatch.setattr(
        cli,
        "enable_exit_node",
        lambda rec, cfg, **kw: {
            "status": "active",
            "mode": "userspace",
            "node": "my-exit",
            "exit_ip": "34.1.2.3",
        },
    )
    res_up = runner.invoke(cli.app, ["exit", "up", "my-exit"])
    assert res_up.exit_code == 0, res_up.output
    assert "Exit node active" in res_up.stdout
    assert "34.1.2.3" in res_up.stdout

    monkeypatch.setattr(
        cli,
        "get_exit_node_status",
        lambda boxes: {
            "backend_state": "Running",
            "active_node": "my-exit",
            "active_online": True,
            "active_ips": ["100.64.0.5"],
            "managed_peers": [
                {
                    "name": "my-exit",
                    "provider": "lightning",
                    "online": True,
                    "approved": True,
                    "active": True,
                    "dns_name": "my-exit.tail.ts.net",
                }
            ],
        },
    )
    res_st = runner.invoke(cli.app, ["exit", "status"])
    assert res_st.exit_code == 0, res_st.output
    assert "my-exit" in res_st.stdout
    assert "approved" in res_st.stdout

    clear_mock = Mock()
    monkeypatch.setattr(cli, "clear_local_exit_node", clear_mock)
    res_off = runner.invoke(cli.app, ["exit", "off"])
    assert res_off.exit_code == 0, res_off.output
    assert "Exit node turned off" in res_off.stdout
    clear_mock.assert_called_once()
