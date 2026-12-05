"""Regression tests for CLI validation, recovery, and output."""

import json
import subprocess
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from gbox import __version__, cli, config, rex_client

runner = CliRunner()


@pytest.fixture(autouse=True)
def local_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_file = tmp_path / "config.json"
    boxes_file = tmp_path / "boxes.json"
    monkeypatch.setattr(cli, "CONFIG_FILE", config_file)
    monkeypatch.setattr(cli, "load_config", partial(config.load_config, config_file))
    monkeypatch.setattr(cli, "save_config", partial(config.save_config, config_file=config_file))
    monkeypatch.setattr(cli, "load_boxes", partial(config.load_boxes, boxes_file))
    monkeypatch.setattr(cli, "upsert_box", partial(config.upsert_box, boxes_file=boxes_file))
    monkeypatch.setattr(cli, "remove_box", partial(config.remove_box, boxes_file=boxes_file))


def box(provider: str = "colab") -> config.BoxRecord:
    return config.BoxRecord("test-box", provider, "T4", "colab", "test-box")


@pytest.mark.parametrize("option", ["--version", "-V", "version"])
def test_version(option: str) -> None:
    result = runner.invoke(cli.app, [option])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == f"gbox {__version__}"


@pytest.mark.parametrize("args", [["-h"], ["up", "-h"]])
def test_short_help(args: list[str]) -> None:
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Usage:" in result.stdout


@pytest.mark.parametrize(
    ("provider", "args", "message"),
    [
        ("colab", ["--gpu", "P100"], "--gpu"),
        ("colab", ["--tpu", "v5e8"], "--tpu"),
        ("kaggle", ["--gpu", "H100"], "--gpu"),
        ("kaggle", ["--tpu", "unknown"], "--tpu"),
        ("kaggle", ["--gpu", "V5E8"], "--gpu"),
        ("kaggle", ["--tpu", "T4"], "--tpu"),
        ("colab", ["--gpu", ""], "--gpu"),
        ("colab", ["--tpu", ""], "--tpu"),
        ("kaggle", ["--gpu", ""], "--gpu"),
        ("kaggle", ["--tpu", ""], "--tpu"),
        ("kaggle", ["--gpu", "T4", "--tpu", ""], "Specify either"),
        ("kaggle", ["--hours", "0"], "--hours"),
        ("kaggle", ["--hours", "-1"], "--hours"),
        ("kaggle", ["--hours", "NaN"], "--hours"),
        ("kaggle", ["--hours", "inf"], "--hours"),
        ("kaggle", ["--hours", "1e308"], "--hours"),
        ("kaggle", ["--idle-mins", "-1"], "--idle-mins"),
        ("kaggle", ["--idle-mins", "1441"], "--idle-mins"),
        ("kaggle", ["--timeout", "0"], "--timeout"),
        ("kaggle", ["--timeout", "1" + "0" * 309], "--timeout"),
        ("colab", ["--timeout", "-1"], "--timeout"),
        ("kaggle", ["--transport", "colab"], "--transport"),
        ("colab", ["--transport", ""], "--transport"),
        ("colab", [""], "Box name cannot be empty"),
        ("colab", ["café"], "ASCII"),
        ("colab", ["K"], "ASCII"),
    ],
)
def test_up_validates_before_provider(
    provider: str, args: list[str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = Mock(side_effect=AssertionError("provider prerequisites were reached"))
    monkeypatch.setattr(cli, f"spawn_{provider}", spawn)
    result = runner.invoke(cli.app, ["up", provider, *args])
    assert result.exit_code == 1, result.output
    assert message in result.stderr
    spawn.assert_not_called()


@pytest.mark.parametrize(
    ("flag", "accelerator"),
    [
        ("--gpu", "T4"),
        ("--gpu", "T4X2"),
        ("--gpu", "P100"),
        ("--gpu", "NVIDIATESLAT4"),
        ("--gpu", "NVIDIATESLAP100"),
        ("--gpu", "CPU"),
        ("--tpu", "TPU"),
        ("--tpu", "V5E8"),
        ("--tpu", "TPUV5E8"),
    ],
)
def test_up_accepts_kaggle_accelerators(
    flag: str, accelerator: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = Mock(return_value=box("kaggle"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, [
        "up", "kaggle", "test-box", flag, accelerator,
        "--hours", "0.5", "--idle-mins", "0", "--timeout", "1",
    ])
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs[flag.removeprefix("--")] == accelerator
    assert spawn.call_args.kwargs["max_hours"] == 0.5
    assert spawn.call_args.kwargs["idle_mins"] == 0
    assert spawn.call_args.kwargs["boot_timeout"] == 1


@pytest.mark.parametrize("provider", ["colab", "kaggle"])
def test_up_rolls_back_when_registry_write_fails(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = box(provider)
    stop = Mock(return_value=(True, ""))
    monkeypatch.setattr(cli, f"spawn_{provider}", Mock(return_value=record))
    monkeypatch.setattr(cli, f"stop_{provider}", stop)
    monkeypatch.setattr(cli, "upsert_box", Mock(side_effect=PermissionError("read-only registry")))
    result = runner.invoke(cli.app, ["up", provider, "test-box"])
    assert result.exit_code == 1
    assert "Could not save box state" in result.stderr
    assert "Box ready" not in result.stdout
    stop.assert_called_once_with(record)


def test_up_reports_cleanup_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "spawn_colab", Mock(return_value=box()))
    monkeypatch.setattr(cli, "stop_colab", Mock(side_effect=OSError("cleanup failed")))
    monkeypatch.setattr(cli, "upsert_box", Mock(side_effect=PermissionError))
    result = runner.invoke(cli.app, ["up", "colab", "test-box"])
    assert result.exit_code == 1
    assert "Could not roll back" in result.stderr
    assert "cleanup failed" in result.stderr


@pytest.mark.parametrize(
    "error", [rex_client.RexError("failed"), subprocess.TimeoutExpired("rex", 15), OSError("failed")]
)
@pytest.mark.parametrize("stage", ["run_rex", "open_app"])
def test_up_open_failure_leaves_box_managed(
    stage: str, error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = box()
    monkeypatch.setattr(cli, "spawn_colab", Mock(return_value=record))
    monkeypatch.setattr(cli, "find_rex_binary", Mock(return_value="/bin/rex"))
    monkeypatch.setattr(cli.shutil, "which", Mock(return_value="/usr/bin/open"))
    monkeypatch.setattr(cli, "run_rex", Mock(side_effect=error if stage == "run_rex" else None))
    monkeypatch.setattr(cli.subprocess, "run", Mock(side_effect=error))
    result = runner.invoke(cli.app, ["up", "colab", "test-box", "--open"])
    assert result.exit_code == 0, result.output
    assert "Could not open Rex" in result.stderr
    assert "Box ready" in result.stdout
    assert cli.load_boxes() == {record.name: record}
    if stage == "open_app":
        cli.subprocess.run.assert_called_once_with(["open", "-a", "Rex"], check=False, timeout=5.0)
    else:
        cli.subprocess.run.assert_not_called()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (subprocess.TimeoutExpired("rex", 30), "timed out"),
        (FileNotFoundError("missing"), "Could not run Rex CLI"),
        (PermissionError("denied"), "Could not run Rex CLI"),
    ],
)
def test_run_rex_wraps_process_failures(
    error: Exception, message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rex_client, "require_rex_binary", Mock(return_value="/bin/rex"))
    monkeypatch.setattr(rex_client.subprocess, "run", Mock(side_effect=error))
    with pytest.raises(rex_client.RexError, match=message) as caught:
        rex_client.run_rex(["version"], check=False)
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("error", [FileNotFoundError("missing"), OSError("failed")])
def test_ssh_reports_exec_failure(error: OSError, monkeypatch: pytest.MonkeyPatch) -> None:
    execvp = Mock(side_effect=error)
    monkeypatch.setattr(cli.os, "execvp", execvp)
    result = runner.invoke(cli.app, ["ssh", "user@example.com", "uname"])
    assert result.exit_code == 1
    assert "Could not run ssh" in result.stderr
    execvp.assert_called_once_with("ssh", ["ssh", "--", "user@example.com", "uname"])


@pytest.mark.parametrize("command", ["logs", "ssh", "stop", "rex"])
def test_lookup_rejects_empty_name(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    load = Mock(side_effect=AssertionError("empty name should fail before lookup"))
    if command != "stop":
        monkeypatch.setattr(cli, "load_boxes", load)
    result = runner.invoke(cli.app, [command, ""])
    assert result.exit_code == 1
    assert "Box name cannot be empty" in result.stderr


@pytest.mark.parametrize("args", [["up", "colab"], ["logs"], ["ssh"], ["stop"]])
def test_long_name_is_truncated(args: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    name = "x" * 500 + "name-tail"
    monkeypatch.setattr(cli.os, "execvp", Mock(side_effect=OSError("missing")))
    result = runner.invoke(cli.app, [*args, name], env={"COLUMNS": "250"})
    assert result.exit_code == 1
    assert "x" * 117 + "..." in result.stderr
    assert "x" * 118 not in result.stderr
    assert "name-tail" not in result.stderr


@pytest.mark.parametrize("subcommand", [["set", "ssh_key", "/tmp/key"], ["unset", "ssh_key"]])
def test_config_writes_fail_cleanly(
    subcommand: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory")
    monkeypatch.setattr(cli, "save_config", partial(config.save_config, config_file=blocked / "config.json"))
    result = runner.invoke(cli.app, ["config", *subcommand])
    assert result.exit_code == 1
    assert "Could not save config" in result.stderr

    result = runner.invoke(cli.app, ["config", *subcommand], env={"HOME": ""})
    assert result.exit_code == 1
    assert "HOME is empty" in result.stderr


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("default_kaggle_gpu", "bogus"),
        ("default_kaggle_gpu", ""),
        ("tailscale_auth_key", "invalid-auth-key"),
        ("tailscale_auth_key", " tskey-auth-abc123"),
        ("tailscale_auth_key", "tskey-auth-abc123\t"),
        ("tailscale_auth_key", "tskey-auth-abc\x1f123"),
        ("tailnet_domain", "tail123.ts.net\n"),
        ("tailnet_domain", "tail123. ts.net"),
        ("tailnet_domain", "-tail123.ts.net"),
        ("default_kaggle_idle_mins", "1441"),
    ],
)
def test_config_set_rejects_invalid_values(key: str, value: str) -> None:
    result = runner.invoke(cli.app, ["config", "set", key, "--", value])
    assert result.exit_code == 1
    assert key in result.stderr
    assert not cli.CONFIG_FILE.exists()


def test_config_set_accepts_valid_values_and_resets_ssh_key() -> None:
    for key, value in (
        ("default_kaggle_gpu", "nvidiateslat4"),
        ("tailnet_domain", "tail123.ts.net"),
        ("tailscale_auth_key", "tskey-auth-abc123"),
        ("ssh_key", "/tmp/key"),
    ):
        result = runner.invoke(cli.app, ["config", "set", key, value])
        assert result.exit_code == 0, result.output
        assert getattr(cli.load_config(), key) == value
        if key == "tailscale_auth_key":
            assert value not in result.stdout

    result = runner.invoke(cli.app, ["config", "set", "ssh_key", ""])
    assert result.exit_code == 0
    assert "auto-detection" in result.stdout
    assert cli.load_config().ssh_key == ""


@pytest.mark.parametrize("timestamp", [None, 42, {}, [], True, "invalid"])
def test_invalid_age_is_unknown(timestamp: object) -> None:
    assert cli._format_age(timestamp) == "?"


def test_list_and_stop_use_record_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = box()
    boxes_file = tmp_path / "boxes.json"
    boxes_file.write_text(json.dumps({"wrong-key": record.to_dict(), "bad": {"name": []}}))
    result = runner.invoke(cli.app, ["ls"])
    assert result.exit_code == 0, result.output
    assert record.name in result.stdout
    assert "skipping invalid box record 'bad'" in result.stderr

    stop = Mock(return_value=(True, ""))
    monkeypatch.setattr(cli, "stop_colab", stop)
    result = runner.invoke(cli.app, ["stop", record.name])
    assert result.exit_code == 0, result.output
    stop.assert_called_once_with(record)
    assert cli.load_boxes() == {}


def test_ls_json_is_strict_and_preserves_strings(tmp_path: Path) -> None:
    boxes = {}
    endpoint = "ssh://" + "a" * 300 + "[dim]"
    for index, hours in enumerate([float("nan"), float("inf"), float("-inf")]):
        record = box()
        record.name = f"box-{index}"
        boxes[record.name] = {**record.to_dict(), "max_hours": hours, "rex_endpoints": [endpoint]}
    (tmp_path / "boxes.json").write_text(json.dumps(boxes))

    result = runner.invoke(cli.app, ["ls", "--json"])
    assert result.exit_code == 0, result.output
    assert "NaN" not in result.stdout
    assert "Infinity" not in result.stdout
    assert [row["max_hours"] for row in json.loads(result.stdout)] == [0.0, 0.0, 0.0]
    assert [row["rex_endpoints"] for row in json.loads(result.stdout)] == [[endpoint]] * 3
