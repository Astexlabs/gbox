"""Tests for the Lightning AI provider."""

from __future__ import annotations

import io
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest

from gbox.config import BoxRecord, GboxConfig, load_config, save_config
from gbox.providers import lightning as lp
from gbox.ssh_config import format_lightning_ssh_block


def _proc(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _cfg(tmp_path: Path, **overrides: object) -> GboxConfig:
    cfg = GboxConfig(ssh_key=str(tmp_path / "id_ed25519"), **overrides)
    return cfg


@pytest.mark.parametrize(
    ("vcpu", "machine"),
    [
        ("2", "CPU_SMALL"),
        ("4", "CPU"),
        ("8", "CPU_X_8"),
        ("16", "CPU_X_16"),
        ("32", "DATA_PREP"),
        ("64", "DATA_PREP_MAX"),
        ("96", "DATA_PREP_ULTRA"),
    ],
)
def test_resolve_lightning_vcpu_machines(vcpu: str, machine: str) -> None:
    assert lp.resolve_lightning_machine(None, vcpu) == machine
    assert lp.lightning_machine_kind(machine) == "vcpu"


@pytest.mark.parametrize(
    ("gpu", "machine"),
    [
        ("CPU", "CPU"),
        ("cpu-4", "CPU"),
        ("CPU_X_2", "CPU_SMALL"),
        ("CPU_X_4", "CPU"),
        ("4vCPU", "CPU"),
        ("H100", "H100"),
        ("h100", "H100"),
        ("T4X2", "T4_X_2"),
        ("H100:4", "H100_X_4"),
        ("H100_X_2", "H100_X_2"),
        ("lit-h100-8", "H100_X_8"),
        ("RTXP6000", "RTXP_6000"),
        ("RTX_PRO_6000", "RTXP_6000"),
        ("lit-t4-1-small", "T4_SMALL"),
        ("lit-h200-141gb-8", "H200_X_8"),
        ("B200:8", "B200_X_8"),
        ("lit-b200x-8", "B200_X_8"),
        ("data-prep-mid", "DATA_PREP"),
    ],
)
def test_resolve_lightning_gpu_machines(gpu: str, machine: str) -> None:
    assert lp.resolve_lightning_machine(gpu, None) == machine
    assert lp.lightning_machine_kind(machine) == ("vcpu" if machine in lp.LIGHTNING_VCPU_COUNTS else "gpu")


@pytest.mark.parametrize(
    ("gpu", "vcpu", "message"),
    [
        ("H100", "4", "Specify either"),
        (None, "3", "Invalid --vcpu"),
        (None, "abc", "Invalid --vcpu"),
        ("P100", None, "Invalid --gpu"),
        ("H100:3", None, "Invalid --gpu"),
        ("", None, "Invalid --gpu"),
    ],
)
def test_resolve_lightning_machine_rejects_invalid(gpu: str | None, vcpu: str | None, message: str) -> None:
    with pytest.raises(lp.LightningError, match=message):
        lp.resolve_lightning_machine(gpu, vcpu)


def test_lightning_ssh_block_format_and_validation() -> None:
    block = format_lightning_ssh_block(
        name="lightning-cpu-abcd",
        studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        identity_file=Path("/Users/test/.ssh/lightning_ed25519"),
    )
    assert "Host lightning-cpu-abcd" in block
    assert "HostName ssh.lightning.ai" in block
    assert "User s_01kr17az4bhtfcvpq0k1n0y93b" in block
    assert 'IdentityFile "/Users/test/.ssh/lightning_ed25519"' in block
    assert "IdentitiesOnly yes" in block
    assert "StrictHostKeyChecking accept-new" in block
    with pytest.raises(ValueError):
        format_lightning_ssh_block(
            name="box",
            studio_id="bad\n  ProxyCommand evil",
            identity_file=Path("/tmp/key"),
        )


def test_lightning_bootstrap_script_compiles() -> None:
    from gbox.bootstrap import build_lightning_bootstrap_script

    script = build_lightning_bootstrap_script(
        box_name="lightning-cpu-1234",
        install_rex=True,
        rex_channel="preview",
    )
    compile(script, "<lightning_bootstrap>", "exec")
    assert "--user" in script
    assert "GBOX_READY_REX=" in script
    assert "GBOX_READY_ALL=1" in script
    cfg_line = next(line for line in script.splitlines() if line.startswith("CFG = "))
    ns: dict = {"json": json}
    exec(cfg_line, ns)
    assert ns["CFG"]["rex_channel"] == "preview"
    assert ns["CFG"]["install_rex"] is True


def test_ensure_lightning_ssh_key_existing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / ".ssh" / "lightning_ed25519"
    key.parent.mkdir()
    key.write_text("private", encoding="utf-8")
    pub = Path(f"{key}.pub")
    pub.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest user@host\n", encoding="utf-8")
    monkeypatch.setattr(lp, "LIGHTNING_SSH_KEY", key)
    resolved_key, pubkey = lp.ensure_lightning_ssh_key()
    assert resolved_key == key
    assert pubkey.startswith("ssh-ed25519 ")


def test_ensure_lightning_ssh_key_generates_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / ".ssh" / "lightning_ed25519"
    monkeypatch.setattr(lp, "LIGHTNING_SSH_KEY", key)
    seen: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        assert args[0].endswith("ssh-keygen")
        assert "-t" in args and "ed25519" in args
        key.write_text("private", encoding="utf-8")
        Path(f"{key}.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest user@host\n", encoding="utf-8")
        return _proc()

    monkeypatch.setattr(lp.shutil, "which", lambda name: "/usr/bin/ssh-keygen" if name == "ssh-keygen" else None)
    monkeypatch.setattr(lp.subprocess, "run", fake_run)
    resolved_key, pubkey = lp.ensure_lightning_ssh_key()
    assert resolved_key == key
    assert pubkey.startswith("ssh-ed25519 ")
    assert seen
    assert (key.parent.stat().st_mode & 0o777) == 0o700


def test_ensure_lightning_ssh_key_rejects_non_ed25519(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / ".ssh" / "lightning_ed25519"
    key.parent.mkdir()
    key.write_text("private", encoding="utf-8")
    Path(f"{key}.pub").write_text("ssh-rsa AAAAB3NzaC1yc2EAAAA test@host\n", encoding="utf-8")
    monkeypatch.setattr(lp, "LIGHTNING_SSH_KEY", key)
    with pytest.raises(lp.LightningError, match="Ed25519"):
        lp.ensure_lightning_ssh_key()


def test_register_lightning_ssh_key_posts_public_key(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        def __enter__(self) -> "FakeResponse":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return b"{}"

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        captured["url"] = request.full_url
        captured["method"] = request.method
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(lp, "_open_lightning_url", fake_urlopen)
    lp.register_lightning_ssh_key("ssh-ed25519 AAAA test", token="tok123")
    assert captured["url"] == "https://platform.lightning.ai/v1/ssh-keys"
    assert captured["method"] == "POST"
    assert captured["headers"]["Authorization"] == "Bearer tok123"
    assert captured["body"]["public_key"] == "ssh-ed25519 AAAA test"


def test_register_lightning_ssh_key_ignores_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(
            request.full_url,
            409,
            "Conflict",
            {},
            io.BytesIO(b'{"error":{"message":"public key already exists"}}'),
        )

    monkeypatch.setattr(lp, "_open_lightning_url", fake_urlopen)
    lp.register_lightning_ssh_key("ssh-ed25519 AAAA test", token="tok123")


def test_register_lightning_ssh_key_reports_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"error":{"message":"temporarily unavailable"}}'),
        )

    monkeypatch.setattr(lp, "_open_lightning_url", fake_urlopen)
    with pytest.raises(lp.LightningError, match="Could not register Lightning SSH key"):
        lp.register_lightning_ssh_key("ssh-ed25519 AAAA test", token="tok123")


def test_register_lightning_ssh_key_uses_cli_token(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args == ["auth", "token"]:
            return _proc("secret-token\n")
        raise AssertionError(args)

    class FakeResponse:
        def __enter__(self) -> "FakeResponse":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return b"{}"

    captured: dict[str, str] = {}

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        captured["auth"] = dict(request.header_items()).get("Authorization", "")
        return FakeResponse()

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "_open_lightning_url", fake_urlopen)
    lp.register_lightning_ssh_key("ssh-ed25519 AAAA test")
    assert calls == [["auth", "token"]]
    assert captured["auth"] == "Bearer secret-token"


def test_run_lightning_sets_teamspace_env(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        captured["env"] = kwargs["env"]
        return _proc("{}")

    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(lp.subprocess, "run", fake_run)
    proc = lp._run_lightning(["studio", "list", "-o", "json"], teamspace="owner/teamspace")
    assert proc.returncode == 0
    assert captured["args"] == ["/bin/lightning", "studio", "list", "-o", "json"]
    assert captured["env"]["LIGHTNING_TEAMSPACE"] == "owner/teamspace"


def test_run_lightning_formats_json_errors_with_hints(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return _proc(
            stderr='{"error":{"message":"no teamspace configured: pass --teamspace"}}',
            returncode=3,
        )

    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(lp.subprocess, "run", fake_run)
    with pytest.raises(lp.LightningError) as caught:
        lp._run_lightning(["studio", "list"])
    msg = str(caught.value)
    assert "no teamspace configured" in msg
    assert "gbox config set lightning_teamspace" in msg
    assert "lightning studio list failed (exit 3)" in msg


def test_run_lightning_adds_login_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return _proc("error: You are not logged in.", returncode=9)

    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(lp.subprocess, "run", fake_run)
    with pytest.raises(lp.LightningError) as caught:
        lp._run_lightning(["studio", "list"])
    assert "lightning login" in str(caught.value)


def test_run_lightning_missing_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda _name: None)
    with pytest.raises(lp.LightningError, match="lightning.*CLI not found"):
        lp.require_lightning_binary()


def _stub_spawn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    list_output: str = "{}",
    start_raises: Exception | None = None,
    probe_ok: bool = True,
    bootstrap_output: str = "GBOX_READY_REX=ssh\nGBOX_READY_ALL=1\n",
    register_raises: Exception | None = None,
) -> tuple[GboxConfig, list[list[str]], dict[str, object]]:
    key = tmp_path / ".ssh" / "lightning_ed25519"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text("private", encoding="utf-8")
    Path(f"{key}.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest user@host\n", encoding="utf-8")
    monkeypatch.setattr(lp, "LIGHTNING_SSH_KEY", key)
    monkeypatch.setattr(lp, "require_lightning_binary", lambda: "/bin/lightning")
    calls: list[list[str]] = []
    captured: dict[str, object] = {}

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "list"]:
            return _proc(list_output)
        if args[:2] == ["studio", "create"]:
            return _proc("")
        if args[:2] == ["studio", "start"]:
            if start_raises is not None:
                raise start_raises
            return _proc("")
        if args[:2] == ["studio", "get"]:
            return _proc(
                json.dumps(
                    {
                        "litbox": {
                            "id": "01kr17az4bhtfcvpq0k1n0y93b",
                            "name": "litbox",
                            "status": "running",
                            "machine": "cpu-4",
                            "teamspace": "p1",
                        }
                    }
                )
            )
        if args[:2] == ["teamspace", "list"]:
            return _proc(json.dumps({"teamspace": {"id": "p1", "name": "teamspace"}}))
        if args[:2] in (["studio", "set-auto-sleep"], ["studio", "set-auto-sleep-time"]):
            return _proc("")
        if args[:2] == ["studio", "run"]:
            if not bootstrap_output:
                return _proc("boom\n", returncode=1)
            return _proc(bootstrap_output)
        if args[:2] == ["studio", "delete"]:
            return _proc("")
        if args[:2] == ["studio", "stop"]:
            return _proc("")
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "upsert_ssh_block", lambda name, block: captured.update(ssh_block=block, ssh_name=name))
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: captured.update(removed_ssh=name))
    monkeypatch.setattr(lp, "probe_ssh", lambda name, **kwargs: (probe_ok, "" if probe_ok else "denied"))

    def fake_register(pubkey: str, **kwargs: object) -> None:
        captured["registered_key"] = pubkey
        if register_raises is not None:
            raise register_raises

    monkeypatch.setattr(lp, "register_lightning_ssh_key", fake_register)
    monkeypatch.setattr(lp, "find_rex_binary", lambda: "/bin/rex")
    monkeypatch.setattr(lp, "register_host", lambda name, endpoints: captured.update(rex_host=(name, endpoints)))
    monkeypatch.setattr(lp, "unregister_host", lambda name: captured.update(unregistered=name))
    return _cfg(tmp_path, lightning_teamspace="owner/teamspace"), calls, captured


def test_spawn_lightning_vcpu_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg, calls, captured = _stub_spawn(monkeypatch, tmp_path)
    statuses: list[str] = []
    record = lp.spawn_lightning(
        name="litbox",
        cfg=cfg,
        vcpu="4",
        idle_mins=30,
        on_status=statuses.append,
    )
    assert record.name == "litbox"
    assert record.provider == "lightning"
    assert record.accelerator == "CPU"
    assert record.transport == "lightning"
    assert record.ssh_host == "litbox"
    assert record.rex_enabled is True
    assert record.rex_endpoints == ["ssh://litbox"]
    assert record.lightning_studio_id == "01kr17az4bhtfcvpq0k1n0y93b"
    assert record.lightning_teamspace == "owner/teamspace"
    assert record.idle_mins == 30
    assert record.max_hours == 0.0
    create = next(args for args in calls if args[:2] == ["studio", "create"])
    assert create == ["studio", "create", "--name", "litbox"]
    start = next(args for args in calls if args[:2] == ["studio", "start"])
    assert start == ["studio", "start", "litbox", "--machine", "CPU"]
    assert any(args[:2] == ["studio", "set-auto-sleep-time"] and args[-1] == "1800" for args in calls)
    assert any(args[:2] == ["studio", "set-auto-sleep"] and args[-1] == "true" for args in calls)
    assert captured["registered_key"].startswith("ssh-ed25519 ")
    assert captured["ssh_name"] == "litbox"
    assert "User s_01kr17az4bhtfcvpq0k1n0y93b" in captured["ssh_block"]
    run_call = next(args for args in calls if args[:2] == ["studio", "run"])
    assert run_call[2] == "litbox"
    assert "base64.b64decode" in run_call[3]
    assert captured["rex_host"] == ("litbox", ["ssh://litbox"])
    assert any("Spawning" not in s and "Lightning Studio" in s for s in statuses)
    assert any("Verifying SSH connectivity" in s for s in statuses)


def test_spawn_lightning_gpu_interruptible_and_auto_sleep_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls, _captured = _stub_spawn(monkeypatch, tmp_path)
    record = lp.spawn_lightning(
        name="litbox",
        cfg=cfg,
        gpu="H100_X_2",
        interruptible=True,
        idle_mins=0,
        max_hours=2.0,
        install_rex=False,
    )
    assert record.accelerator == "H100_X_2"
    assert record.rex_enabled is False
    assert record.rex_endpoints == []
    assert record.idle_mins == 0
    start = next(args for args in calls if args[:2] == ["studio", "start"])
    assert start == [
        "studio",
        "start",
        "litbox",
        "--machine",
        "H100_X_2",
        "--interruptible",
        "--max-runtime",
        "7200",
    ]
    assert any(
        args == ["studio", "set-auto-sleep", "litbox", "false"] for args in calls
    )
    assert not any(args[:2] == ["studio", "run"] for args in calls)


def test_spawn_lightning_rejects_existing_studio(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg, calls, _captured = _stub_spawn(monkeypatch, tmp_path, list_output=json.dumps({"litbox": {"id": "other"}}))
    with pytest.raises(lp.LightningError, match="already exists"):
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4")
    assert not any(args[:2] == ["studio", "create"] for args in calls)


def test_spawn_lightning_rolls_back_when_start_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg, calls, captured = _stub_spawn(
        monkeypatch, tmp_path, start_raises=lp.LightningError("start failed")
    )
    with pytest.raises(lp.LightningError, match="start failed"):
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4")
    assert any(args[:2] == ["studio", "delete"] and "-y" in args for args in calls)
    assert "ssh_block" not in captured


def test_spawn_lightning_rolls_back_when_probe_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg, calls, captured = _stub_spawn(
        monkeypatch, tmp_path, probe_ok=False, register_raises=lp.LightningError("bad key")
    )
    with pytest.raises(lp.LightningError) as caught:
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4")
    msg = str(caught.value)
    assert "SSH endpoint did not become reachable" in msg
    assert "bad key" in msg
    assert any(args[:2] == ["studio", "delete"] for args in calls)
    assert captured["removed_ssh"] == "litbox"
    assert not any(args[:2] == ["studio", "run"] for args in calls)


def test_spawn_lightning_rolls_back_when_bootstrap_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls, captured = _stub_spawn(monkeypatch, tmp_path, bootstrap_output="")
    with pytest.raises(lp.LightningError, match="bootstrap did not report readiness"):
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4")
    assert any(args[:2] == ["studio", "delete"] for args in calls)
    assert captured["removed_ssh"] == "litbox"


def test_spawn_lightning_tolerates_registration_failure_when_ssh_works(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls, _captured = _stub_spawn(
        monkeypatch, tmp_path, register_raises=lp.LightningError("already exists")
    )
    record = lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4", install_rex=False)
    assert record.rex_enabled is False
    assert record.lightning_studio_id.startswith("01kr")


def test_stop_lightning_success(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    cleaned: dict[str, object] = {}
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "from-id"]:
            return _proc(json.dumps({"litbox": {"id": "sid", "name": "litbox"}}))
        return _proc("")

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: cleaned.update(ssh=name))
    monkeypatch.setattr(lp, "unregister_host", lambda name: cleaned.update(rex=name))
    record = BoxRecord(
        "litbox", "lightning", "CPU", "lightning", "litbox",
        rex_enabled=True, lightning_studio_id="sid", lightning_teamspace="owner/teamspace",
    )
    ok, detail = lp.stop_lightning(record)
    assert (ok, detail) == (True, "")
    assert ["studio", "stop", "litbox"] in calls
    assert ["studio", "delete", "litbox", "-y"] in calls
    assert cleaned == {"ssh": "litbox", "rex": "litbox"}


def test_stop_lightning_treats_missing_studio_as_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(
        lp,
        "_run_lightning",
        lambda args, **kwargs: _proc(stderr="error: no studio named litbox", returncode=4),
    )
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: None)
    monkeypatch.setattr(lp, "unregister_host", lambda name: None)
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=False)
    assert lp.stop_lightning(record) == (True, "")


def test_stop_lightning_reports_remote_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[1] == "stop":
            return _proc("")
        return _proc(stderr="error: network unreachable", returncode=1)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: None)
    monkeypatch.setattr(lp, "unregister_host", lambda name: None)
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=False)
    ok, detail = lp.stop_lightning(record)
    assert ok is False
    assert "network unreachable" in detail


def test_stop_lightning_missing_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: None)
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: None)
    monkeypatch.setattr(lp, "unregister_host", lambda name: None)
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=False)
    ok, detail = lp.stop_lightning(record)
    assert ok is False
    assert "lightning" in detail


def test_fetch_lightning_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        lp,
        "_run_lightning",
        lambda args, **kwargs: _proc(json.dumps({"litbox": {"status": "running"}})),
    )
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=False)
    output = lp.fetch_lightning_logs(record)
    assert '"status": "running"' in output


def test_query_lightning_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "list"]:
            return _proc(
                json.dumps(
                    {
                        "litbox": {
                            "name": "litbox",
                            "status": "running",
                            "machine": "cpu-4",
                            "auto_sleep": True,
                            "auto_sleep_time": 1800,
                            "teamspace": "p1",
                        }
                    }
                )
            )
        if args[:2] == ["organization", "list"]:
            return _proc(json.dumps({"acme": {"name": "acme", "is_personal": True}}))
        if args[:2] == ["organization", "get-monthly-summary"]:
            return _proc(
                json.dumps(
                    [
                        {
                            "period_start": "2026-12-01T00:00:00Z",
                            "period_end": "2026-12-31T23:59:59Z",
                            "total_credits_purchased": 20.0,
                            "total_credits_remaining": 12.5,
                        }
                    ]
                )
            )
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    result = lp.query_lightning_usage("owner/teamspace")
    assert result["studios_error"] is None
    assert result["credits_error"] is None
    assert result["studios"][0]["name"] == "litbox"
    assert result["credits"][0]["total_credits_remaining"] == 12.5
    assert calls[0] == ["studio", "list", "-o", "json"]
    summary = next(args for args in calls if args[:2] == ["organization", "get-monthly-summary"])
    assert "--start" in summary and "-o" in summary and "json" in summary


def test_query_lightning_usage_reports_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise lp.LightningError("not logged in")

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    result = lp.query_lightning_usage("")
    assert "not logged in" in result["studios_error"]
    assert "not logged in" in result["credits_error"]


def test_box_record_roundtrip_lightning_fields(tmp_path: Path) -> None:
    rec = BoxRecord(
        "litbox",
        "lightning",
        "CPU_X_8",
        "lightning",
        "litbox",
        rex_endpoints=["ssh://litbox"],
        lightning_studio_id="0123abc",
        lightning_teamspace="owner/teamspace",
    )
    loaded = BoxRecord.from_dict(rec.to_dict())
    assert loaded == rec
    bad = rec.to_dict()
    bad["lightning_studio_id"] = "-oProxyCommand=evil"
    with pytest.raises(ValueError):
        BoxRecord.from_dict(bad)


def test_config_lightning_teamspace_roundtrip_and_invalid(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg = GboxConfig(lightning_teamspace="owner/teamspace", default_lightning_machine="H100_X_2")
    save_config(cfg, cfg_file)
    loaded = load_config(cfg_file)
    assert loaded.lightning_teamspace == "owner/teamspace"
    assert loaded.default_lightning_machine == "H100_X_2"

    cfg_file.write_text(json.dumps({"lightning_teamspace": "owner/team space"}))
    assert load_config(cfg_file).lightning_teamspace == ""

    with pytest.raises(ValueError):
        save_config(GboxConfig(lightning_teamspace="-bad"))


def test_ensure_lightning_ssh_key_derives_missing_pub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / ".ssh" / "lightning_ed25519"
    key.parent.mkdir()
    key.write_text("private", encoding="utf-8")
    monkeypatch.setattr(lp, "LIGHTNING_SSH_KEY", key)

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return _proc("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest user@host\n")

    monkeypatch.setattr(lp.shutil, "which", lambda name: "/usr/bin/ssh-keygen" if name == "ssh-keygen" else None)
    monkeypatch.setattr(lp.subprocess, "run", fake_run)
    _key, pubkey = lp.ensure_lightning_ssh_key()
    assert pubkey.startswith("ssh-ed25519 ")
    assert Path(f"{key}.pub").read_text(encoding="utf-8").strip() == pubkey
    assert (key.stat().st_mode & 0o777) == 0o600


def test_register_lightning_ssh_key_rejects_invalid_cloud_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIGHTNING_CLOUD_URL", "not-a-url")
    with pytest.raises(lp.LightningError, match="Invalid LIGHTNING_CLOUD_URL"):
        lp.register_lightning_ssh_key("ssh-ed25519 AAAA test", token="tok")


def test_parse_json_output_surfaces_lockdown_message() -> None:
    with pytest.raises(lp.LightningError) as caught:
        lp._parse_json_output(
            "lightning studio list is temporarily unavailable. More information: https://platform.lightning.ai/recovery\n",
            "Lightning studio list",
        )
    assert "temporarily unavailable" in str(caught.value)


def test_lightning_auth_status_and_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    outputs = iter([
        _proc("lightning 2026.12.14\n"),
        _proc("User    alice\nSource  login\n"),
        _proc(stderr="error: You are not logged in.", returncode=9),
    ])
    monkeypatch.setattr(lp.subprocess, "run", lambda *args, **kwargs: next(outputs))
    assert lp.lightning_version() == "lightning 2026.12.14"
    ok, detail = lp.lightning_auth_status()
    assert ok is True
    assert detail == "User alice · Source login"
    ok, detail = lp.lightning_auth_status()
    assert ok is False
    assert "not logged in" in detail


def test_register_lightning_ssh_key_rejects_redirects() -> None:
    handler = lp._RejectRedirects()
    with pytest.raises(lp.LightningError, match="redirected"):
        handler.redirect_request(
            None, None, 302, "Found", {}, "https://evil.example/steal"
        )


def test_register_lightning_ssh_key_does_not_ignore_unrelated_exists_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_open(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"error":{"message":"User does not exist"}}'),
        )

    monkeypatch.setattr(lp, "_open_lightning_url", fake_open)
    with pytest.raises(lp.LightningError, match="User does not exist"):
        lp.register_lightning_ssh_key("ssh-ed25519 AAAA test", token="tok")


def test_register_lightning_ssh_key_name_tracks_key_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[str] = []

    class FakeResponse:
        def __enter__(self) -> "FakeResponse":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return b"{}"

    def fake_open(request: urllib.request.Request, timeout: float) -> FakeResponse:
        captured.append(json.loads(request.data.decode("utf-8"))["name"])
        return FakeResponse()

    monkeypatch.setattr(lp, "_open_lightning_url", fake_open)
    lp.register_lightning_ssh_key("ssh-ed25519 AAAA test", token="tok")
    assert captured[0].startswith("lightning@")
    assert "-" in captured[0]


def test_spawn_lightning_rejects_injected_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg, calls, _captured = _stub_spawn(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        lp.spawn_lightning(name="box\nHost evil\n  ProxyCommand id", cfg=cfg, vcpu="4")
    assert calls == []


def test_spawn_lightning_tolerates_auth_token_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls, _captured = _stub_spawn(
        monkeypatch,
        tmp_path,
        register_raises=subprocess.TimeoutExpired("lightning", 20),
    )
    record = lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4", install_rex=False)
    assert record.lightning_studio_id.startswith("01kr")


def test_spawn_lightning_rex_disabled_when_local_rex_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls, _captured = _stub_spawn(monkeypatch, tmp_path)
    monkeypatch.setattr(lp, "find_rex_binary", lambda: None)
    record = lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4")
    assert record.rex_enabled is False
    assert record.rex_endpoints == ["ssh://litbox"]


def test_spawn_lightning_cleanup_error_does_not_mask_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls, _captured = _stub_spawn(monkeypatch, tmp_path, probe_ok=False)
    monkeypatch.setattr(lp, "remove_ssh_block", MockSideEffect(PermissionError("locked")))
    with pytest.raises(lp.LightningError, match="SSH endpoint did not become reachable"):
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4")


class MockSideEffect:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def __call__(self, *args: object, **kwargs: object) -> None:
        raise self.error


@pytest.mark.parametrize(
    ("text", "missing"),
    [
        ("error: no studio named litbox", True),
        ("error: Studio 'litbox' not found", True),
        ("GET /v1/projects/p1/cloudspaces/abc failed with status 404", True),
        ("error: teamspace not found", False),
        ("error: permission denied", False),
        ("", False),
    ],
)
def test_is_missing_studio_is_specific(text: str, missing: bool) -> None:
    assert lp._is_missing_studio(text) is missing


def test_stop_lightning_does_not_treat_teamspace_error_as_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(
        lp,
        "_run_lightning",
        lambda args, **kwargs: _proc(stderr="error: teamspace not found", returncode=4),
    )
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: None)
    monkeypatch.setattr(lp, "unregister_host", lambda name: None)
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=False)
    ok, detail = lp.stop_lightning(record)
    assert ok is False
    assert "teamspace not found" in detail


def test_stop_lightning_error_without_output_has_exit_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(
        lp, "_run_lightning", lambda args, **kwargs: _proc("", "", returncode=1)
    )
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: None)
    monkeypatch.setattr(lp, "unregister_host", lambda name: None)
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=False)
    ok, detail = lp.stop_lightning(record)
    assert ok is False
    assert "exit 1" in detail


def test_stop_lightning_cleanup_error_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(lp, "_run_lightning", lambda args, **kwargs: _proc(""))
    monkeypatch.setattr(lp, "remove_ssh_block", MockSideEffect(PermissionError("locked")))
    monkeypatch.setattr(lp, "unregister_host", MockSideEffect(RuntimeError("broken")))
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=True)
    assert lp.stop_lightning(record) == (True, "")


def test_stop_lightning_invalid_teamspace_keeps_local_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: called.append(name))
    monkeypatch.setattr(lp, "unregister_host", lambda name: called.append(name))
    record = BoxRecord(
        "litbox", "lightning", "CPU", "lightning", "litbox",
        rex_enabled=False, lightning_teamspace="bad space",
    )
    ok, detail = lp.stop_lightning(record)
    assert ok is False
    assert "lightning_teamspace" in detail
    assert called == []


@pytest.mark.parametrize("gpu", ["CPU:1", "CPU:4", "CPU_X_1", "CPU_1"])
def test_cpu_colon_and_one_count_forms_rejected(gpu: str) -> None:
    with pytest.raises(lp.LightningError):
        lp.resolve_lightning_machine(gpu, None)


def test_credits_prefer_teamspace_org(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["organization", "list"]:
            return _proc(
                json.dumps(
                    {
                        "personal": {"name": "personal", "is_personal": True},
                        "acme": {"name": "acme", "is_personal": False},
                    }
                )
            )
        if args[:2] == ["organization", "get-monthly-summary"]:
            return _proc("[]")
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    lp._query_lightning_credits("acme/teamspace")
    summary = next(args for args in calls if args[:2] == ["organization", "get-monthly-summary"])
    assert summary[2] == "acme"


def test_box_record_rejects_invalid_lightning_fields() -> None:
    base = {
        "name": "litbox",
        "provider": "lightning",
        "accelerator": "CPU",
        "transport": "lightning",
        "ssh_host": "litbox",
    }
    with pytest.raises(ValueError):
        BoxRecord.from_dict({**base, "lightning_teamspace": "bad space"})
    with pytest.raises(ValueError):
        BoxRecord.from_dict({**base, "lightning_studio_id": "bad id"})
    with pytest.raises(ValueError):
        BoxRecord.from_dict({**base, "idle_mins": -1})


def test_lightning_ssh_key_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / ".ssh" / "lightning_ed25519"
    key.parent.mkdir()
    monkeypatch.setattr(lp, "LIGHTNING_SSH_KEY", key)
    assert lp.lightning_ssh_key_ready() is False
    Path(f"{key}.pub").write_text("ssh-ed25519 AAAA test\n", encoding="utf-8")
    assert lp.lightning_ssh_key_ready() is True
    Path(f"{key}.pub").write_text("ssh-rsa AAAA test\n", encoding="utf-8")
    assert lp.lightning_ssh_key_ready() is False


def test_teamspace_env_takes_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LIGHTNING_TEAMSPACE", "envowner/envspace")
    cfg = _cfg(tmp_path, lightning_teamspace="cfgowner/cfgspace")
    assert lp.effective_lightning_teamspace(cfg) == "envowner/envspace"
    assert lp.resolve_lightning_teamspace(cfg) == "envowner/envspace"
    monkeypatch.delenv("LIGHTNING_TEAMSPACE")
    assert lp.resolve_lightning_teamspace(cfg) == "cfgowner/cfgspace"


def test_spawn_lightning_pins_default_teamspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("LIGHTNING_TEAMSPACE", raising=False)
    cfg, _calls, _captured = _stub_spawn(monkeypatch, tmp_path)
    cfg.lightning_teamspace = ""
    record = lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4", install_rex=False)
    assert record.lightning_teamspace == "teamspace"


def test_spawn_lightning_rejects_max_runtime_below_one_second(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls, _captured = _stub_spawn(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="at least 1 second"):
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4", max_hours=0.0001, install_rex=False)


def test_spawn_lightning_adds_max_runtime_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls, _captured = _stub_spawn(
        monkeypatch, tmp_path, start_raises=lp.LightningError("max runtime is required for this machine")
    )
    with pytest.raises(lp.LightningError) as caught:
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4", install_rex=False)
    assert "pass --hours" in str(caught.value)
    assert any(args[:2] == ["studio", "delete"] for args in calls)


def test_stop_lightning_verifies_studio_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    cleaned: list[str] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["studio", "from-id"]:
            return _proc(json.dumps({"renamed": {"id": "sid", "name": "renamed"}}))
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: cleaned.append(name))
    monkeypatch.setattr(lp, "unregister_host", lambda name: cleaned.append(name))
    record = BoxRecord(
        "litbox", "lightning", "CPU", "lightning", "litbox",
        rex_enabled=True, lightning_studio_id="sid", lightning_teamspace="owner/teamspace",
    )
    ok, detail = lp.stop_lightning(record)
    assert ok is False
    assert "Refusing to stop by name" in detail
    assert cleaned == []


def test_stop_lightning_skips_cli_when_id_already_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    calls: list[list[str]] = []
    cleaned: list[str] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "from-id"]:
            return _proc(stderr="error: no studio with id sid", returncode=4)
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: cleaned.append("ssh"))
    monkeypatch.setattr(lp, "unregister_host", lambda name: cleaned.append("rex"))
    record = BoxRecord(
        "litbox", "lightning", "CPU", "lightning", "litbox",
        rex_enabled=True, lightning_studio_id="sid", lightning_teamspace="owner/teamspace",
    )
    assert lp.stop_lightning(record) == (True, "")
    assert calls == [["studio", "from-id", "sid", "-o", "json"]]
    assert cleaned == ["ssh", "rex"]


def test_stop_lightning_keeps_local_entries_on_remote_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    cleaned: list[str] = []
    monkeypatch.setattr(
        lp, "_run_lightning", lambda args, **kwargs: _proc(stderr="error: network down", returncode=1)
    )
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: cleaned.append(name))
    monkeypatch.setattr(lp, "unregister_host", lambda name: cleaned.append(name))
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=True)
    ok, detail = lp.stop_lightning(record)
    assert ok is False
    assert "network down" in detail
    assert cleaned == []


def test_fetch_lightning_logs_verifies_studio_id(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["studio", "from-id"]:
            return _proc(json.dumps({"litbox": {"id": "sid", "name": "renamed", "status": "running"}}))
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    record = BoxRecord(
        "litbox", "lightning", "CPU", "lightning", "litbox",
        rex_enabled=False, lightning_studio_id="sid",
    )
    with pytest.raises(lp.LightningError, match="belongs to"):
        lp.fetch_lightning_logs(record)


def test_credits_bare_teamspace_resolves_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["teamspace", "owner"]:
            return _proc(json.dumps({"name": "acme", "type": "organization"}))
        if args[:2] == ["organization", "list"]:
            return _proc(
                json.dumps(
                    {
                        "personal": {"name": "personal", "is_personal": True},
                        "acme": {"name": "acme", "is_personal": False},
                    }
                )
            )
        if args[:2] == ["organization", "get-monthly-summary"]:
            return _proc("[]")
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    lp._query_lightning_credits("teamspace")
    summary = next(args for args in calls if args[:2] == ["organization", "get-monthly-summary"])
    assert summary[2] == "acme"


def test_run_lightning_success_output_with_lockdown_phrase_does_not_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return _proc("temporarily unavailable https://platform.lightning.ai/recovery\n")

    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(lp.subprocess, "run", fake_run)
    proc = lp._run_lightning(["studio", "list"])
    assert proc.returncode == 0


def test_spawn_lightning_does_not_create_ssh_key_when_list_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = tmp_path / ".ssh" / "lightning_ed25519"
    monkeypatch.setattr(lp, "LIGHTNING_SSH_KEY", key)
    monkeypatch.setattr(lp, "require_lightning_binary", lambda: "/bin/lightning")
    monkeypatch.setattr(
        lp,
        "_run_lightning",
        lambda args, **kwargs: (_ for _ in ()).throw(lp.LightningError("no teamspace configured")),
    )
    with pytest.raises(lp.LightningError, match="no teamspace configured"):
        lp.spawn_lightning(name="litbox", cfg=_cfg(tmp_path), vcpu="2")
    assert not key.exists()


def test_stop_lightning_succeeds_when_stop_fails_but_delete_reports_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleaned: dict[str, object] = {}
    monkeypatch.setattr(lp.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[1] == "stop":
            return _proc(stderr="error: stop timed out", returncode=1)
        if args[1] == "delete":
            return _proc(stderr="error: studio litbox not found", returncode=4)
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "remove_ssh_block", lambda name: cleaned.update(ssh=name))
    monkeypatch.setattr(lp, "unregister_host", lambda name: cleaned.update(rex=name))
    record = BoxRecord("litbox", "lightning", "CPU", "lightning", "litbox", rex_enabled=True)
    assert lp.stop_lightning(record) == (True, "")
    assert cleaned == {"ssh": "litbox", "rex": "litbox"}


def test_query_lightning_usage_falls_back_to_activity_on_403(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "list"]:
            return _proc("{}")
        if args[:2] == ["organization", "list"]:
            return _proc(json.dumps({"acme": {"name": "acme", "is_personal": True}}))
        if args[:2] == ["organization", "get-monthly-summary"]:
            raise lp.LightningError(
                "lightning organization get-monthly-summary failed (exit 10): "
                "GET /v1/billing/monthly-summary failed with status 403: Unauthorized"
            )
        if args[:2] == ["organization", "get-activity"]:
            return _proc(
                json.dumps(
                    {
                        "has_more": True,
                        "total_cost": 0.0,
                        "total_saved_cost": 0.02004,
                        "usage": [
                            {
                                "resource_name": "gbox-e2e-cpu4",
                                "resource_type": "lightning_code",
                                "billed_time_seconds": 100,
                                "cost": 0.0,
                                "saved_cost": 0.0,
                            },
                            {
                                "resource_name": "gbox-e2e-cpu4",
                                "resource_type": "lightning_code",
                                "billed_time_seconds": 164,
                                "cost": 0.0,
                                "saved_cost": 0.02004,
                            },
                        ],
                    }
                )
            )
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    result = lp.query_lightning_usage("")
    assert result["credits"] == []
    assert result["credits_error"] is None
    activity = result["activity"]
    assert activity["org"] == "acme"
    assert activity["has_more"] is True
    assert activity["total_cost"] == 0.0
    assert len(activity["usage"]) == 1
    assert activity["usage"][0]["billed_time_seconds"] == 264.0
    assert activity["usage"][0]["saved_cost"] == pytest.approx(0.02004)
    assert any(args[:2] == ["organization", "get-activity"] for args in calls)


def test_query_lightning_usage_keeps_credits_error_when_activity_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["studio", "list"]:
            return _proc("{}")
        if args[:2] == ["organization", "list"]:
            return _proc(json.dumps({"acme": {"name": "acme", "is_personal": True}}))
        if args[:2] == ["organization", "get-monthly-summary"]:
            raise lp.LightningError("status 403: Unauthorized")
        if args[:2] == ["organization", "get-activity"]:
            raise lp.LightningError("activity failed")
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    result = lp.query_lightning_usage("")
    assert result["activity"] is None
    assert "403" in result["credits_error"]


def test_query_lightning_usage_skips_activity_on_non_403_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "list"]:
            return _proc("{}")
        if args[:2] == ["organization", "list"]:
            return _proc(json.dumps({"acme": {"name": "acme", "is_personal": True}}))
        if args[:2] == ["organization", "get-monthly-summary"]:
            raise lp.LightningError("network timeout")
        raise AssertionError(args)

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    result = lp.query_lightning_usage("")
    assert result["activity"] is None
    assert "network timeout" in result["credits_error"]
    assert not any(args[:2] == ["organization", "get-activity"] for args in calls)


def test_run_lightning_retry_recovers_from_transient_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = {"count": 0}
    sleeps: list[float] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise lp.LightningError("HTTP 503 Service Unavailable")
        return _proc('{"ok": true}')

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp.time, "sleep", sleeps.append)
    proc = lp._run_lightning_retry(["studio", "list", "-o", "json"])
    assert proc.stdout == '{"ok": true}'
    assert attempts["count"] == 3
    assert len(sleeps) == 2


def test_run_lightning_retry_does_not_retry_permanent_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = {"count": 0}

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        attempts["count"] += 1
        raise lp.LightningError("HTTP 403 Forbidden")

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    with pytest.raises(lp.LightningError, match="403"):
        lp._run_lightning_retry(["studio", "list", "-o", "json"])
    assert attempts["count"] == 1


def test_get_lightning_studio_status_states(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = BoxRecord(
        name="vcpu-dev",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="vcpu-dev",
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        lightning_teamspace="owner/ts",
    )
    monkeypatch.setattr(lp.shutil, "which", lambda _name: "/usr/local/bin/lightning")

    monkeypatch.setattr(
        lp,
        "get_lightning_studio_by_id",
        lambda _sid, _ts="": {"id": rec.lightning_studio_id, "name": "vcpu-dev", "status": "Stopped", "machine": "CPU_X_8"},
    )
    st = lp.get_lightning_studio_status(rec)
    assert st["state"] == "sleeping"
    assert st["machine"] == "CPU_X_8"

    monkeypatch.setattr(lp, "get_lightning_studio_by_id", lambda _sid, _ts="": None)
    assert lp.get_lightning_studio_status(rec)["state"] == "missing"

    monkeypatch.setattr(
        lp,
        "get_lightning_studio_by_id",
        lambda _sid, _ts="": {"id": rec.lightning_studio_id, "name": "other-box", "status": "Running"},
    )
    assert lp.get_lightning_studio_status(rec)["state"] == "mismatch"


def test_sleep_lightning_stops_without_deleting(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = BoxRecord(
        name="vcpu-dev",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="vcpu-dev",
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        lightning_teamspace="owner/ts",
    )
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "from-id"]:
            return _proc(json.dumps({"id": rec.lightning_studio_id, "name": "vcpu-dev", "status": "Running"}))
        if args[:2] == ["studio", "stop"]:
            return _proc("")
        raise AssertionError(args)

    monkeypatch.setattr(lp.shutil, "which", lambda _name: "/usr/local/bin/lightning")
    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    ok, detail = lp.sleep_lightning(rec)
    assert ok is True
    assert detail == ""
    assert any(c[:2] == ["studio", "stop"] for c in calls)
    assert not any(c[:2] == ["studio", "delete"] for c in calls)


def test_sleep_lightning_short_circuits_when_already_sleeping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = BoxRecord(
        name="vcpu-dev",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="vcpu-dev",
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
    )
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return _proc(json.dumps({"id": rec.lightning_studio_id, "name": "vcpu-dev", "status": "Stopped"}))

    monkeypatch.setattr(lp.shutil, "which", lambda _name: "/usr/local/bin/lightning")
    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    ok, detail = lp.sleep_lightning(rec)
    assert ok is True
    assert detail == ""
    assert not any(c[:2] == ["studio", "stop"] for c in calls)


def test_start_lightning_wakes_and_restores_rex(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = BoxRecord(
        name="vcpu-dev",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="vcpu-dev",
        rex_enabled=True,
        rex_endpoints=["ssh://vcpu-dev"],
        created_at="2026-01-01T00:00:00+00:00",
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        lightning_teamspace="owner/ts",
        cloned_from="golden-vcpu",
        idle_mins=30,
    )
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "from-id"]:
            return _proc(json.dumps({"id": rec.lightning_studio_id, "name": "vcpu-dev", "status": "Stopped"}))
        if args[:2] == ["studio", "start"]:
            return _proc("")
        if args[:2] == ["studio", "get"]:
            return _proc(json.dumps({"id": rec.lightning_studio_id, "name": "vcpu-dev", "status": "Running", "machine": "CPU_X_8"}))
        if args[:2] == ["studio", "run"]:
            return _proc("GBOX_READY_REX=ssh\nGBOX_READY_ALL=1\n")
        raise AssertionError(args)

    key = tmp_path / "lightning_ed25519"
    monkeypatch.setattr(lp, "require_lightning_binary", lambda: "/usr/local/bin/lightning")
    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "ensure_lightning_ssh_key", lambda: (key, "ssh-ed25519 AAAA test@host"))
    monkeypatch.setattr(lp, "register_lightning_ssh_key", lambda _pub: None)
    monkeypatch.setattr(lp, "upsert_ssh_block", lambda _name, _block: None)
    monkeypatch.setattr(lp, "probe_ssh", lambda *_a, **_kw: (True, ""))
    monkeypatch.setattr(lp, "find_rex_binary", lambda: "/usr/local/bin/rex")
    monkeypatch.setattr(lp, "register_host", lambda *_a, **_kw: None)

    updated = lp.start_lightning(rec, GboxConfig(), vcpu="8")
    assert updated.accelerator == "CPU_X_8"
    assert updated.created_at == rec.created_at
    assert updated.cloned_from == "golden-vcpu"
    assert updated.idle_mins == 30
    assert updated.rex_enabled is True
    assert ["studio", "start", "vcpu-dev", "--machine", "CPU_X_8"] in calls
    assert any(c[:2] == ["studio", "run"] for c in calls)


def test_clone_lightning_duplicates_and_tracks_lineage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    source_rec = BoxRecord(
        name="golden-vcpu",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="golden-vcpu",
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        lightning_teamspace="owner/ts",
    )

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "from-id"]:
            return _proc(json.dumps({"id": source_rec.lightning_studio_id, "name": "golden-vcpu", "status": "Running", "machine": "CPU"}))
        if args[:2] == ["studio", "list"]:
            return _proc(json.dumps({"golden-vcpu": {"id": source_rec.lightning_studio_id}}))
        if args[:2] == ["studio", "duplicate"]:
            return _proc(json.dumps({"id": "01kr99cloneid0000000000000", "name": "worker-1", "status": "Running", "machine": "CPU_X_8"}))
        if args[:2] == ["studio", "set-auto-sleep-time"]:
            return _proc("")
        if args[:2] == ["studio", "set-auto-sleep"]:
            return _proc("")
        if args[:2] == ["studio", "run"]:
            return _proc("GBOX_READY_REX=ssh\nGBOX_READY_ALL=1\n")
        raise AssertionError(args)

    key = tmp_path / "lightning_ed25519"
    monkeypatch.setattr(lp, "require_lightning_binary", lambda: "/usr/local/bin/lightning")
    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "ensure_lightning_ssh_key", lambda: (key, "ssh-ed25519 AAAA test@host"))
    monkeypatch.setattr(lp, "register_lightning_ssh_key", lambda _pub: None)
    monkeypatch.setattr(lp, "upsert_ssh_block", lambda _name, _block: None)
    monkeypatch.setattr(lp, "probe_ssh", lambda *_a, **_kw: (True, ""))
    monkeypatch.setattr(lp, "find_rex_binary", lambda: "/usr/local/bin/rex")
    monkeypatch.setattr(lp, "register_host", lambda *_a, **_kw: None)

    cloned = lp.clone_lightning(
        source_name="golden-vcpu",
        dest_name="worker-1",
        cfg=GboxConfig(),
        source_record=source_rec,
        vcpu="8",
        idle_mins=20,
    )
    assert cloned.name == "worker-1"
    assert cloned.cloned_from == "golden-vcpu"
    assert cloned.accelerator == "CPU_X_8"
    assert cloned.lightning_studio_id == "01kr99cloneid0000000000000"
    assert cloned.idle_mins == 20
    assert cloned.rex_enabled is True
    assert [
        "studio",
        "duplicate",
        "golden-vcpu",
        "--name",
        "worker-1",
        "--machine",
        "CPU_X_8",
        "-o",
        "json",
    ] in calls


def test_clone_lightning_rolls_back_only_clone_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    removed_ssh: list[str] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "get"]:
            return _proc(json.dumps({"id": "01sourceid0000000000000000", "name": "golden", "status": "Running", "machine": "CPU"}))
        if args[:2] == ["studio", "list"]:
            return _proc("{}")
        if args[:2] == ["studio", "duplicate"]:
            return _proc(json.dumps({"id": "01cloneid00000000000000000", "name": "clone-fail", "status": "Running", "machine": "CPU"}))
        if args[:2] == ["studio", "delete"]:
            return _proc("")
        raise AssertionError(args)

    key = tmp_path / "lightning_ed25519"
    monkeypatch.setattr(lp, "require_lightning_binary", lambda: "/usr/local/bin/lightning")
    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "ensure_lightning_ssh_key", lambda: (key, "ssh-ed25519 AAAA test@host"))
    monkeypatch.setattr(lp, "register_lightning_ssh_key", lambda _pub: None)
    monkeypatch.setattr(lp, "upsert_ssh_block", lambda _name, _block: None)
    monkeypatch.setattr(lp, "remove_ssh_block", removed_ssh.append)
    monkeypatch.setattr(lp, "probe_ssh", lambda *_a, **_kw: (False, "connection refused"))

    with pytest.raises(lp.LightningError, match="did not become reachable"):
        lp.clone_lightning(
            source_name="golden",
            dest_name="clone-fail",
            cfg=GboxConfig(lightning_teamspace="owner/teamspace"),
        )

    assert ["studio", "delete", "clone-fail", "-y"] in calls
    assert not any(c[:2] == ["studio", "delete"] and c[2] == "golden" for c in calls)
    assert removed_ssh == ["clone-fail"]


def test_switch_lightning_machine_updates_accelerator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = BoxRecord(
        name="vcpu-dev",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="vcpu-dev",
        rex_enabled=True,
        rex_endpoints=["ssh://vcpu-dev"],
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        lightning_teamspace="owner/ts",
    )
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "from-id"]:
            return _proc(json.dumps({"id": rec.lightning_studio_id, "name": "vcpu-dev", "status": "Running"}))
        if args[:2] == ["studio", "switch-machine"]:
            return _proc("")
        if args[:2] == ["studio", "get"]:
            return _proc(json.dumps({"id": rec.lightning_studio_id, "name": "vcpu-dev", "status": "Running", "machine": "CPU_X_16"}))
        if args[:2] == ["studio", "run"]:
            return _proc("GBOX_READY_REX=ssh\nGBOX_READY_ALL=1\n")
        raise AssertionError(args)

    key = tmp_path / "lightning_ed25519"
    monkeypatch.setattr(lp, "require_lightning_binary", lambda: "/usr/local/bin/lightning")
    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "ensure_lightning_ssh_key", lambda: (key, "ssh-ed25519 AAAA test@host"))
    monkeypatch.setattr(lp, "register_lightning_ssh_key", lambda _pub: None)
    monkeypatch.setattr(lp, "upsert_ssh_block", lambda _name, _block: None)
    monkeypatch.setattr(lp, "probe_ssh", lambda *_a, **_kw: (True, ""))
    monkeypatch.setattr(lp, "find_rex_binary", lambda: "/usr/local/bin/rex")
    monkeypatch.setattr(lp, "register_host", lambda *_a, **_kw: None)

    updated = lp.switch_lightning_machine(rec, GboxConfig(), vcpu="16", interruptible=True)
    assert updated.accelerator == "CPU_X_16"
    assert ["studio", "switch-machine", "vcpu-dev", "CPU_X_16", "--interruptible"] in calls


def test_attach_lightning_never_deletes_remote_studio_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    removed_ssh: list[str] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["studio", "get"]:
            return _proc(json.dumps({"id": "01existing0000000000000000", "name": "existing-box", "status": "Running", "machine": "CPU"}))
        raise AssertionError(args)

    key = tmp_path / "lightning_ed25519"
    monkeypatch.setattr(lp, "require_lightning_binary", lambda: "/usr/local/bin/lightning")
    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp, "ensure_lightning_ssh_key", lambda: (key, "ssh-ed25519 AAAA test@host"))
    monkeypatch.setattr(lp, "register_lightning_ssh_key", lambda _pub: None)
    monkeypatch.setattr(lp, "upsert_ssh_block", lambda _name, _block: None)
    monkeypatch.setattr(lp, "remove_ssh_block", removed_ssh.append)
    monkeypatch.setattr(lp, "probe_ssh", lambda *_a, **_kw: (False, "ssh failed"))

    with pytest.raises(lp.LightningError, match="did not become reachable"):
        lp.attach_lightning(
            name="existing-box",
            cfg=GboxConfig(lightning_teamspace="owner/teamspace"),
        )

    assert not any(c[:2] == ["studio", "delete"] for c in calls)
    assert removed_ssh == ["existing-box"]


def test_spawn_lightning_browser_login_keeps_studio_when_ssh_key_unregistered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls, captured = _stub_spawn(
        monkeypatch,
        tmp_path,
        probe_ok=False,
        register_raises=lp.LightningError(
            "Could not register Lightning SSH key: this credential can't call "
            "SSHPublicKeyService/CreateSSHPublicKey, which declares no authorization rule"
        ),
    )
    monkeypatch.setattr(
        lp,
        "probe_ssh",
        lambda name, **kwargs: (False, "s_123@ssh.lightning.ai: Permission denied (publickey)."),
    )
    statuses: list[str] = []
    record = lp.spawn_lightning(
        name="litbox",
        cfg=cfg,
        vcpu="4",
        install_rex=False,
        on_status=statuses.append,
    )
    assert record.transport == "lightning-cli"
    assert record.rex_enabled is False
    assert not any(args[:2] == ["studio", "delete"] for args in calls)
    assert any("lightning.ai/settings/keys" in s for s in statuses)


def test_spawn_lightning_vcpu_2_insufficient_balance_suggests_4_vcpu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls, _captured = _stub_spawn(
        monkeypatch,
        tmp_path,
        start_raises=lp.LightningError("lightning studio start failed (exit 1): insufficient balance"),
    )
    with pytest.raises(lp.LightningError) as caught:
        lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="2", install_rex=False)
    msg = str(caught.value)
    assert "2 vCPU" in msg
    assert "--vcpu 4" in msg


def test_resolve_lightning_teamspace_auto_picks_single_and_lists_multiple(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LIGHTNING_TEAMSPACE", raising=False)
    monkeypatch.setattr(lp, "_has_lightning_cli_teamspace_config", lambda: False)
    monkeypatch.setattr(lp, "list_lightning_teamspaces", lambda: ["astexlabs-org/gbox"])
    assert lp.resolve_lightning_teamspace(GboxConfig()) == "astexlabs-org/gbox"

    monkeypatch.setattr(
        lp,
        "list_lightning_teamspaces",
        lambda: ["astexlabs-org/ableez", "astexlabs-org/gbox"],
    )
    with pytest.raises(lp.LightningError) as caught:
        lp.resolve_lightning_teamspace(GboxConfig())
    msg = str(caught.value)
    assert "astexlabs-org/ableez" in msg
    assert "astexlabs-org/gbox" in msg
    assert "gbox config set lightning_teamspace" in msg


def test_resolved_lightning_ssh_key_uses_config_and_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    custom = tmp_path / "lightning_gbox_ed25519"
    cfg = GboxConfig(lightning_ssh_key=str(custom))
    monkeypatch.delenv("GBOX_LIGHTNING_SSH_KEY", raising=False)
    assert lp.resolved_lightning_ssh_key(cfg) == custom

    env_path = tmp_path / "env_key_ed25519"
    monkeypatch.setenv("GBOX_LIGHTNING_SSH_KEY", str(env_path))
    assert lp.resolved_lightning_ssh_key(cfg) == env_path


def test_lightning_rex_bootstrap_falls_back_to_ssh_when_studio_run_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls, captured = _stub_spawn(monkeypatch, tmp_path)
    orig_run = lp._run_lightning

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["studio", "run"]:
            raise lp.LightningError("status 403: Studio command access refused")
        return orig_run(args, **kwargs)

    ssh_calls: list[list[str]] = []

    def fake_subprocess_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        ssh_calls.append(args)
        return _proc("GBOX_READY_REX=ssh\nGBOX_READY_ALL=1\n")

    monkeypatch.setattr(lp, "_run_lightning", fake_run)
    monkeypatch.setattr(lp.subprocess, "run", fake_subprocess_run)
    record = lp.spawn_lightning(name="litbox", cfg=cfg, vcpu="4", install_rex=True)
    assert record.rex_enabled is True
    assert any(cmd[0] == "ssh" and "python3" in cmd for cmd in ssh_calls)
