"""Regression tests for CLI validation, recovery, and output."""

import json
import re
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


def write_config(**overrides: object) -> None:
    cli.CONFIG_FILE.write_text(json.dumps(overrides), encoding="utf-8")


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
    assert "Failed after" in result.stdout
    assert "Done in" not in result.stdout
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


@pytest.mark.parametrize(
    ("args", "present", "absent"),
    [
        ([], ["T4", "L4", "G4", "A100", "H100", "T4X2", "P100", "v5e1", "V5E8", "CPU"], []),
        (["colab"], ["A100", "H100", "v6e1"], ["P100", "T4X2", "V5E8"]),
        (["kaggle"], ["T4X2", "P100", "V5E8"], ["A100", "H100", "v5e1", "v6e1"]),
        (["COLAB"], ["A100"], ["P100"]),
    ],
)
def test_gpus_lists_provider_types(args: list[str], present: list[str], absent: list[str]) -> None:
    result = runner.invoke(cli.app, ["gpus", *args])
    assert result.exit_code == 0, result.output
    for value in present:
        assert value in result.stdout
    for value in absent:
        assert value not in result.stdout
    assert "gbox usage" in result.stdout


def test_gpus_json_matches_supported_catalog() -> None:
    result = runner.invoke(cli.app, ["gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    by_key = {(row["provider"], row["type"]): row for row in rows}

    assert {row["type"] for row in rows if row["provider"] == "colab" and row["kind"] == "gpu"} == {
        "T4",
        "L4",
        "G4",
        "A100",
        "H100",
    }
    assert by_key[("colab", "T4")]["is_default"] is True
    assert by_key[("colab", "v5e1")]["flag"] == "--tpu"
    assert by_key[("kaggle", "T4")]["is_default"] is True
    assert by_key[("kaggle", "T4")]["accelerator"] == "NvidiaTeslaT4"
    assert by_key[("kaggle", "P100")]["accelerator"] == "NvidiaTeslaP100"
    assert by_key[("kaggle", "V5E8")]["accelerator"] == "TpuV5E8"
    assert by_key[("kaggle", "CPU")]["kind"] == "cpu"


def test_gpus_json_filters_by_provider() -> None:
    result = runner.invoke(cli.app, ["gpus", "kaggle", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert rows
    assert {row["provider"] for row in rows} == {"kaggle"}


@pytest.mark.parametrize("provider", ["bogus", "", "  "])
def test_gpus_rejects_unknown_provider(provider: str) -> None:
    result = runner.invoke(cli.app, ["gpus", provider])
    assert result.exit_code == 1, result.output
    assert "Unknown provider" in result.stderr


def test_gpus_appears_in_help() -> None:
    result = runner.invoke(cli.app, ["--help"])
    assert result.exit_code == 0, result.output
    for group in ("kaggle", "colab", "box"):
        assert group in result.stdout
    provider_help = runner.invoke(cli.app, ["kaggle", "--help"])
    assert provider_help.exit_code == 0, provider_help.output
    assert "gpus" in provider_help.stdout
    assert "spawn" in provider_help.stdout
    assert "usage" in provider_help.stdout


@pytest.mark.parametrize(
    ("overrides", "provider", "expected_type"),
    [
        ({"default_kaggle_gpu": "nvidiateslat4"}, "kaggle", "T4"),
        ({"default_kaggle_gpu": "NVIDIATESLAT4"}, "kaggle", "T4"),
        ({"default_kaggle_gpu": "NvidiaTeslaP100"}, "kaggle", "P100"),
        ({"default_kaggle_gpu": "nvidiateslap100"}, "kaggle", "P100"),
        ({"default_kaggle_gpu": "t4x2"}, "kaggle", "T4X2"),
        ({"default_colab_gpu": "a100"}, "colab", "A100"),
        ({"default_colab_gpu": "cpu"}, "colab", "CPU"),
        ({"default_kaggle_gpu": "cpu"}, "kaggle", "CPU"),
    ],
)
def test_gpus_canonicalizes_stored_default(
    overrides: dict[str, object], provider: str, expected_type: str
) -> None:
    write_config(**overrides)
    result = runner.invoke(cli.app, ["gpus", provider, "--json"])
    assert result.exit_code == 0, result.output
    assert "Warning" not in result.stderr
    rows = json.loads(result.stdout)
    defaults = [row for row in rows if row["provider"] == provider and row["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["type"] == expected_type


@pytest.mark.parametrize(
    ("overrides", "provider", "key"),
    [
        ({"default_kaggle_gpu": "bogus"}, "kaggle", "default_kaggle_gpu"),
        ({"default_colab_gpu": "BOGUS"}, "colab", "default_colab_gpu"),
        ({"default_kaggle_gpu": " T4 "}, "kaggle", "default_kaggle_gpu"),
        ({"default_colab_gpu": " T4"}, "colab", "default_colab_gpu"),
    ],
)
def test_gpus_warns_on_invalid_stored_default(
    overrides: dict[str, object], provider: str, key: str
) -> None:
    write_config(**overrides)
    result = runner.invoke(cli.app, ["gpus", provider, "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert "Warning" in result.stderr
    assert key in result.stderr
    assert "is not a supported type" in result.stderr
    assert not any(row["is_default"] for row in rows if row["provider"] == provider)


def test_gpus_warns_for_each_invalid_default_in_scope() -> None:
    write_config(default_colab_gpu="BOGUS", default_kaggle_gpu="bogus", default_lightning_machine="bogus")
    result = runner.invoke(cli.app, ["gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert not any(row["is_default"] for row in rows)
    assert "default_colab_gpu 'BOGUS'" in result.stderr
    assert "default_kaggle_gpu 'bogus'" in result.stderr
    assert "default_lightning_machine 'bogus'" in result.stderr


def test_gpus_does_not_warn_for_out_of_scope_invalid_default() -> None:
    write_config(default_kaggle_gpu="bogus")
    result = runner.invoke(cli.app, ["gpus", "colab", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)
    assert "Warning" not in result.stderr
    assert "default_kaggle_gpu" not in result.stderr


def test_gpus_valid_defaults_do_not_warn() -> None:
    result = runner.invoke(cli.app, ["gpus", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)
    assert "Warning" not in result.stderr


def test_gpus_p100_note() -> None:
    result = runner.invoke(cli.app, ["gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    expected_keys = {"provider", "type", "kind", "flag", "accelerator", "is_default", "example", "note"}
    for row in rows:
        assert set(row.keys()) == expected_keys
    by_key = {(row["provider"], row["type"]): row for row in rows}
    p100 = by_key[("kaggle", "P100")]
    assert p100["note"] == "Retired upstream; sessions run on a replacement GPU"
    assert "retired" in p100["note"].lower()
    for row in rows:
        if row["provider"] == "lightning" and row["kind"] == "vcpu":
            if row["flag"] == "--vcpu":
                assert row["note"] == f"{row['example'].rsplit(' ', 1)[-1]} vCPU"
            else:
                assert row["note"] == f"alias of {row['accelerator']}"
            continue
        if not (row["provider"] == "kaggle" and row["type"] == "P100"):
            assert row["note"] == ""


def test_gpus_table_shows_p100_note() -> None:
    result = runner.invoke(cli.app, ["gpus", "kaggle"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "Note" in result.stdout
    assert "Retired upstream" in result.stdout


def test_gpus_describes_canonical_types() -> None:
    result = runner.invoke(cli.app, ["gpus", "colab"])
    assert result.exit_code == 0, result.output
    assert "Canonical types accepted" in result.stdout
    help_result = runner.invoke(cli.app, ["gpus", "--help"])
    assert help_result.exit_code == 0, help_result.output
    assert "canonical" in help_result.stdout.lower()


def test_kaggle_gpus_footer_names_kaggle_spawn() -> None:
    result = runner.invoke(cli.app, ["kaggle", "gpus"])
    assert result.exit_code == 0, result.output
    assert "`gbox kaggle spawn`" in result.stdout
    assert "`gbox spawn`" not in result.stdout


def test_colab_gpus_footer_names_colab_spawn() -> None:
    result = runner.invoke(cli.app, ["colab", "gpus"])
    assert result.exit_code == 0, result.output
    assert "`gbox colab spawn`" in result.stdout
    assert "`gbox spawn`" not in result.stdout


def test_gpus_footer_names_both_provider_spawns() -> None:
    result = runner.invoke(cli.app, ["gpus"])
    assert result.exit_code == 0, result.output
    assert "`gbox kaggle spawn`" in result.stdout
    assert "`gbox colab spawn`" in result.stdout
    assert "`gbox spawn`" not in result.stdout


def test_up_help_mentions_p100_retired() -> None:
    result = runner.invoke(cli.app, ["up", "--help"])
    assert result.exit_code == 0, result.output
    assert "P100" in result.stdout
    assert "retired" in result.stdout.lower()


@pytest.mark.parametrize(
    "provider",
    [
        "[red]bogus[/red]",
        "bogus\ninjected",
        "\x1b[31mbogus\x1b[0m",
        "x" * 5000,
        "tskey-supersecretvalue123456",
    ],
)
def test_gpus_rejects_unsafe_provider(provider: str) -> None:
    result = runner.invoke(cli.app, ["gpus", provider])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "Unknown provider" in result.stderr


def test_gpus_rejects_markup_provider() -> None:
    result = runner.invoke(cli.app, ["gpus", "[red]bogus[/red]"])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "[red]bogus[/red]" in result.stderr


def test_gpus_rejects_newline_provider() -> None:
    result = runner.invoke(cli.app, ["gpus", "bogus\ninjected"])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "bogus\ninjected" not in result.stderr
    assert "bogusinjected" in result.stderr
    quoted = result.stderr.split("'")[1]
    assert "\n" not in quoted


def test_gpus_rejects_ansi_provider() -> None:
    result = runner.invoke(cli.app, ["gpus", "\x1b[31mbogus\x1b[0m"])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "\x1b" not in result.stderr
    assert "bogus" in result.stderr


def test_gpus_rejects_long_provider() -> None:
    result = runner.invoke(cli.app, ["gpus", "x" * 5000], env={"COLUMNS": "250"})
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "x" * 117 + "..." in result.stderr
    assert "x" * 118 not in result.stderr
    assert len(result.stderr) < 500


def test_gpus_rejects_secret_provider() -> None:
    secret = "tskey-supersecretvalue123456"
    result = runner.invoke(cli.app, ["gpus", secret])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert secret not in result.stderr
    assert "supersecretvalue" not in result.stderr
    assert "tskey-[REDACTED]" in result.stderr


@pytest.mark.parametrize("command", ["gpus", "up", "usage"])
def test_unknown_provider_is_sanitized_in_all_commands(command: str) -> None:
    secret = "tskey-supersecretvalue123456"
    result = runner.invoke(cli.app, [command, secret])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "Unknown provider" in result.stderr
    assert secret not in result.stderr
    assert "\x1b" not in result.stderr


@pytest.mark.parametrize("provider", ["", "  "])
def test_usage_rejects_empty_provider(provider: str) -> None:
    result = runner.invoke(cli.app, ["usage", provider])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "Unknown provider" in result.stderr


def test_gpus_examples_track_configured_default() -> None:
    write_config(default_colab_gpu="A100")
    result = runner.invoke(cli.app, ["gpus", "colab"])
    assert result.exit_code == 0, result.output
    assert "gbox colab spawn --gpu A100" in result.stdout
    assert "gbox colab spawn --gpu T4" not in result.stdout


def test_gpus_examples_use_canonical_kaggle_default() -> None:
    write_config(default_kaggle_gpu="nvidiateslat4")
    result = runner.invoke(cli.app, ["gpus", "kaggle"])
    assert result.exit_code == 0, result.output
    assert "gbox kaggle spawn --gpu T4" in result.stdout
    assert "--gpu nvidiateslat4" not in result.stdout.lower()


def test_gpus_examples_fall_back_without_default() -> None:
    write_config(default_colab_gpu="BOGUS")
    result = runner.invoke(cli.app, ["gpus", "colab"])
    assert result.exit_code == 0, result.output
    assert "Warning" in result.stderr
    assert "gbox colab spawn --gpu T4" in result.stdout


def test_gpus_catalog_matches_resolvers() -> None:
    rows = cli._gpu_rows(cli.load_config(), None)
    assert rows
    for row in rows:
        if row["provider"] == "lightning":
            if row["kind"] == "vcpu" and row["flag"] == "--vcpu":
                assert cli.resolve_lightning_machine(None, row["example"].rsplit(" ", 1)[-1]) == row["accelerator"]
            else:
                assert cli.resolve_lightning_machine(row["type"], None) == row["accelerator"]
        elif row["provider"] == "colab":
            if row["kind"] == "tpu":
                _, label = cli.resolve_colab_accelerator(None, row["type"])
            else:
                _, label = cli.resolve_colab_accelerator(row["type"], None)
            assert label == row["accelerator"]
        else:
            if row["kind"] == "tpu":
                acc_id, *_ = cli.resolve_kaggle_accelerator(None, row["type"])
            else:
                acc_id, *_ = cli.resolve_kaggle_accelerator(row["type"], None)
            assert (acc_id or "CPU") == row["accelerator"]
    by_key = {(row["provider"], row["type"]): row for row in rows}
    assert by_key[("kaggle", "T4")]["accelerator"] == "NvidiaTeslaT4"
    assert by_key[("kaggle", "T4X2")]["accelerator"] == "NvidiaTeslaT4"


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "0s"), (59, "59s"), (60, "1m 00s"), (272, "4m 32s"), (3600, "60m 00s"), (-5, "0s")],
)
def test_elapsed_label(seconds: float, expected: str) -> None:
    assert cli._elapsed_label(seconds) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0m 16s / 5m 00s", "16s/5m"),
        ("4m 32s / 5m 00s", "4m32s/5m"),
        ("1m 04s / 1m 30s", "1m4s/1m30s"),
        ("1m 04s / 0m 45s", "1m4s/45s"),
        ("0m 05s", "5s"),
        ("45s", "45s"),
        ("soon", "soon"),
    ],
)
def test_compact_waited(text: str, expected: str) -> None:
    assert cli._compact_waited(text) == expected


def _ordered_positions(output: str, markers: list[str]) -> list[int]:
    positions = [output.index(marker) for marker in markers]
    assert positions == sorted(positions), output
    return positions


def test_up_shows_persistent_acquisition_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_spawn(**kwargs):
        on_status = kwargs["on_status"]
        on_status("Pushing private Kaggle kernel 'tester/gbox-test-box' (T4, cloudflared)...")
        on_status("Waiting for Kaggle kernel 'tester/gbox-test-box' to boot and open tunnel...")
        on_status('Kaggle status (0m 16s / 5m 00s): tester/gbox-test-box has status "KernelWorkerStatus.QUEUED"')
        on_status('Kaggle status (0m 32s / 5m 00s): tester/gbox-test-box has status "KernelWorkerStatus.QUEUED"')
        on_status('Kaggle status (0m 48s / 5m 00s): tester/gbox-test-box has status "KernelWorkerStatus.RUNNING"')
        on_status("Configuring ~/.ssh/config host 'test-box'...")
        on_status("Configuring ~/.ssh/config host 'test-box'...")
        on_status("Verifying SSH connectivity to 'test-box'...")
        return box("kaggle")

    monkeypatch.setattr(cli, "spawn_kaggle", fake_spawn)
    result = runner.invoke(cli.app, ["up", "kaggle", "test-box"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    out = result.stdout
    _ordered_positions(
        out,
        [
            "Spawning kaggle box 'test-box'",
            "Pushing private Kaggle kernel",
            "Waiting for Kaggle kernel",
            "KernelWorkerStatus.QUEUED",
            "KernelWorkerStatus.RUNNING",
            "Configuring ~/.ssh/config host 'test-box'",
            "Verifying SSH connectivity to 'test-box'",
            "Done in",
            "Box ready:",
        ],
    )
    assert out.count("KernelWorkerStatus.QUEUED") == 1
    assert out.count("Configuring ~/.ssh/config host 'test-box'") == 1
    assert "(waited 48s/5m)" in out
    assert "(waited 0m 48s / 5m 00s)" not in out
    assert "[+" in out
    assert "├─" in out


def test_up_acquisition_tree_marks_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_spawn(**kwargs):
        kwargs["on_status"]("Pushing private Kaggle kernel 'tester/gbox-test-box' (T4, cloudflared)...")
        kwargs["on_status"]("Rolling back Kaggle kernel 'tester/gbox-test-box' after failure...")
        raise cli.KaggleError("boot timed out")

    monkeypatch.setattr(cli, "spawn_kaggle", fake_spawn)
    result = runner.invoke(cli.app, ["up", "kaggle", "test-box"])
    assert result.exit_code == 1, result.output
    assert "Pushing private Kaggle kernel" in result.stdout
    assert "Rolling back Kaggle kernel" in result.stdout
    assert "└─" in result.stdout
    assert "Failed after" in result.stdout
    assert "Box ready:" not in result.stdout
    assert "boot timed out" in result.stderr


def test_up_validation_failure_has_no_acquisition_header(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(side_effect=AssertionError("provider prerequisites were reached"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, ["up", "kaggle", "test-box", "--gpu", "H100"])
    assert result.exit_code == 1, result.output
    assert "Spawning kaggle box" not in result.stdout
    spawn.assert_not_called()


def test_up_acquisition_log_finishes_on_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_spawn(**kwargs):
        kwargs["on_status"]("Pushing private Kaggle kernel 'tester/gbox-test-box' (T4, cloudflared)...")
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "spawn_kaggle", fake_spawn)
    result = runner.invoke(cli.app, ["up", "kaggle", "test-box"])
    assert result.exit_code == 130
    assert "Pushing private Kaggle kernel" in result.stdout
    assert "Failed after" in result.stdout


def test_up_triggers_autoupdate_after_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "spawn_colab", Mock(return_value=box()))
    trigger = Mock()
    monkeypatch.setattr(cli, "_maybe_autoupdate", trigger)
    result = runner.invoke(cli.app, ["up", "colab", "test-box"])
    assert result.exit_code == 0, result.output
    trigger.assert_called_once_with()


def test_ls_does_not_trigger_autoupdate(monkeypatch: pytest.MonkeyPatch) -> None:
    trigger = Mock()
    monkeypatch.setattr(cli, "_maybe_autoupdate", trigger)
    result = runner.invoke(cli.app, ["ls"])
    assert result.exit_code == 0, result.output
    trigger.assert_not_called()


def test_stop_triggers_autoupdate_after_success(monkeypatch: pytest.MonkeyPatch) -> None:
    record = box()
    cli.upsert_box(record)
    monkeypatch.setattr(cli, "stop_colab", Mock(return_value=(True, "")))
    trigger = Mock()
    monkeypatch.setattr(cli, "_maybe_autoupdate", trigger)
    result = runner.invoke(cli.app, ["stop", record.name])
    assert result.exit_code == 0, result.output
    trigger.assert_called_once_with()


def test_config_set_triggers_autoupdate(monkeypatch: pytest.MonkeyPatch) -> None:
    trigger = Mock()
    monkeypatch.setattr(cli, "_maybe_autoupdate", trigger)
    result = runner.invoke(cli.app, ["config", "set", "rex_channel", "stable"])
    assert result.exit_code == 0, result.output
    trigger.assert_called_once_with()


def test_maybe_autoupdate_spawns_detached_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    popen = Mock()
    monkeypatch.setattr(cli.updater, "should_check", lambda: True)
    monkeypatch.setattr(cli.subprocess, "Popen", popen)
    cli._maybe_autoupdate()
    popen.assert_called_once_with(
        [cli.sys.executable, "-E", "-P", "-m", "gbox.cli", "_autoupdate"],
        cwd="/",
        stdin=cli.subprocess.DEVNULL,
        stdout=cli.subprocess.DEVNULL,
        stderr=cli.subprocess.DEVNULL,
    )


def test_maybe_autoupdate_skips_when_throttled(monkeypatch: pytest.MonkeyPatch) -> None:
    popen = Mock()
    monkeypatch.setattr(cli.updater, "should_check", lambda: False)
    monkeypatch.setattr(cli.subprocess, "Popen", popen)
    cli._maybe_autoupdate()
    popen.assert_not_called()


def test_maybe_autoupdate_swallows_spawn_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli.updater, "should_check", lambda: True)
    monkeypatch.setattr(cli.subprocess, "Popen", Mock(side_effect=OSError("no spawn")))
    cli._maybe_autoupdate()


def test_autoupdate_worker_is_hidden_and_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    help_result = runner.invoke(cli.app, ["--help"])
    assert help_result.exit_code == 0, help_result.output
    assert "_autoupdate" not in help_result.stdout

    seen: dict[str, object] = {}

    def fake_check_and_update(**kwargs):
        seen.update(kwargs)
        stop = kwargs["on_update_start"]("9.9.9")
        stop(True, "9.9.9")
        return "updated"

    loader_started: list[str] = []

    def fake_loader(latest: str):
        loader_started.append(latest)
        return lambda ok, ver: None

    monkeypatch.setattr(cli.updater, "check_and_update", fake_check_and_update)
    monkeypatch.setattr(cli, "_start_update_loader", fake_loader)
    result = runner.invoke(cli.app, ["_autoupdate"])
    assert result.exit_code == 0, result.output
    assert seen["current_version"] == cli.__version__
    assert loader_started == ["9.9.9"]


def _stub_update(monkeypatch: pytest.MonkeyPatch, latest: str | None, install=None, ref: str | None = None) -> Mock:
    found = None if latest is None else (latest, ref or f"v{latest}")
    monkeypatch.setattr(cli.updater, "fetch_latest_ref", lambda: found)
    monkeypatch.setattr(cli.updater, "write_state", lambda *_args: None)
    mock_install = install if install is not None else Mock(
        return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    )
    monkeypatch.setattr(cli.updater, "default_install", mock_install)
    return mock_install


def test_update_already_current(monkeypatch: pytest.MonkeyPatch) -> None:
    install = _stub_update(monkeypatch, cli.__version__)
    result = runner.invoke(cli.app, ["update"])
    assert result.exit_code == 0, result.output
    assert "up to date" in result.stdout
    assert cli.__version__ in result.stdout
    install.assert_not_called()


def test_update_check_only_reports_available(monkeypatch: pytest.MonkeyPatch) -> None:
    install = _stub_update(monkeypatch, "9.9.9")
    result = runner.invoke(cli.app, ["update", "--check"])
    assert result.exit_code == 0, result.output
    assert "Update available" in result.stdout
    assert "9.9.9" in result.stdout
    install.assert_not_called()


def test_update_installs_newer_version(monkeypatch: pytest.MonkeyPatch) -> None:
    install = _stub_update(monkeypatch, "9.9.9")
    result = runner.invoke(cli.app, ["update"])
    assert result.exit_code == 0, result.output
    assert "Updated gbox to 9.9.9" in result.stdout
    install.assert_called_once_with(ref="v9.9.9")


def test_update_check_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    install = _stub_update(monkeypatch, None)
    result = runner.invoke(cli.app, ["update"])
    assert result.exit_code == 1, result.output
    assert "Could not check for updates" in result.stderr
    assert "uv tool install --force" in result.stderr
    install.assert_not_called()


def test_update_install_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = Mock(
        return_value=subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="error: network unreachable"
        )
    )
    _stub_update(monkeypatch, "9.9.9", install=failed)
    result = runner.invoke(cli.app, ["update"])
    assert result.exit_code == 1, result.output
    assert "Update failed" in result.stderr
    assert "network unreachable" in result.stderr
    assert "uv tool install --force" in " ".join(result.stderr.split())


def test_update_install_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    missing = Mock(side_effect=OSError("uv not found"))
    _stub_update(monkeypatch, "9.9.9", install=missing)
    result = runner.invoke(cli.app, ["update"])
    assert result.exit_code == 1, result.output
    assert "Update failed" in result.stderr
    assert "uv not found" in result.stderr


def test_update_install_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    slow = Mock(side_effect=subprocess.TimeoutExpired("uv", 300))
    _stub_update(monkeypatch, "9.9.9", install=slow)
    result = runner.invoke(cli.app, ["update"])
    assert result.exit_code == 1, result.output
    assert "Update failed" in result.stderr
    assert "uv tool install --force" in result.stderr


def test_update_install_failure_without_output(monkeypatch: pytest.MonkeyPatch) -> None:
    silent = Mock(
        return_value=subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
    )
    _stub_update(monkeypatch, "9.9.9", install=silent)
    result = runner.invoke(cli.app, ["update"])
    assert result.exit_code == 1, result.output
    assert "Update failed" in result.stderr
    assert "exit 1" in result.stderr


def test_kaggle_spawn_canonical_path(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box("kaggle"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, ["kaggle", "spawn", "test-box", "--gpu", "T4"])
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs["name"] == "test-box"
    assert spawn.call_args.kwargs["gpu"] == "T4"
    assert "Box ready:" in result.stdout
    assert "gbox kaggle spawn" in result.stdout


def test_colab_spawn_canonical_path(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box())
    monkeypatch.setattr(cli, "spawn_colab", spawn)
    result = runner.invoke(cli.app, ["colab", "spawn", "test-box", "--gpu", "L4"])
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs["name"] == "test-box"
    assert spawn.call_args.kwargs["gpu"] == "L4"
    assert "Box ready:" in result.stdout


def test_box_ls_rm_and_log_canonical_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    record = box("kaggle")
    cli.upsert_box(record)
    monkeypatch.setattr(cli, "stop_kaggle", Mock(return_value=(True, "")))
    monkeypatch.setattr(cli, "fetch_kaggle_logs", Mock(return_value="hello-log-line"))

    listed = runner.invoke(cli.app, ["box", "ls"])
    assert listed.exit_code == 0, listed.output
    assert record.name in listed.stdout

    logged = runner.invoke(cli.app, ["box", "log", record.name])
    assert logged.exit_code == 0, logged.output
    assert "hello-log-line" in logged.stdout

    removed = runner.invoke(cli.app, ["box", "rm", record.name])
    assert removed.exit_code == 0, removed.output
    assert cli.load_boxes() == {}


def test_box_ssh_canonical_path(monkeypatch: pytest.MonkeyPatch) -> None:
    execvp = Mock(side_effect=OSError("missing"))
    monkeypatch.setattr(cli.os, "execvp", execvp)
    result = runner.invoke(cli.app, ["box", "ssh", "user@example.com", "uname"])
    assert result.exit_code == 1, result.output
    assert "Could not run ssh" in result.stderr


def test_provider_gpus_and_usage_canonical_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    gpus = runner.invoke(cli.app, ["kaggle", "gpus", "--json"])
    assert gpus.exit_code == 0, gpus.output
    rows = json.loads(gpus.stdout)
    assert rows
    assert {row["provider"] for row in rows} == {"kaggle"}

    monkeypatch.setattr(
        cli,
        "_query_kaggle_quota",
        lambda: (
            [
                {
                    "resource": "GPU",
                    "used": "0.00h",
                    "remaining": "30.00h",
                    "total": "30.00h",
                    "refreshAt": "2026-12-12",
                }
            ],
            None,
        ),
    )
    monkeypatch.setattr(
        cli, "_query_colab_usage", Mock(side_effect=AssertionError("colab must not be queried"))
    )
    usage = runner.invoke(cli.app, ["kaggle", "usage"])
    assert usage.exit_code == 0, usage.output
    assert "Kaggle Weekly Quota" in usage.stdout
    assert "30.00h" in usage.stdout


@pytest.mark.parametrize("args", [["box", "rm", "--all", "somename"], ["stop", "--all", "somename"]])
def test_rm_all_with_name_is_rejected(args: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    record = box()
    cli.upsert_box(record)
    stop = Mock(return_value=(True, ""))
    monkeypatch.setattr(cli, "stop_colab", stop)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 1, result.output
    assert "not both" in result.stderr
    stop.assert_not_called()
    assert cli.load_boxes() == {record.name: record}


def test_rm_unknown_box_redacts_secret() -> None:
    secret = "tskey-secretAAAA1111BBBB2222"
    result = runner.invoke(cli.app, ["box", "rm", secret])
    assert result.exit_code == 1, result.output
    assert secret not in result.stderr
    assert "tskey-[REDACTED]" in result.stderr


def test_ssh_unknown_box_redacts_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "tskey-secretAAAA1111BBBB2222"
    monkeypatch.setattr(cli.os, "execvp", Mock(side_effect=OSError("missing")))
    result = runner.invoke(cli.app, ["box", "ssh", secret])
    assert result.exit_code == 1, result.output
    assert secret not in result.stderr
    assert "tskey-[REDACTED]" in result.stderr


def test_kaggle_spawn_canonical_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box("kaggle"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, [
        "kaggle", "spawn", "test-box", "--gpu", "T4", "--transport", "cloudflared",
        "--hours", "0.5", "--idle-mins", "5", "--timeout", "60", "--no-rex",
    ])
    assert result.exit_code == 0, result.output
    kwargs = spawn.call_args.kwargs
    assert kwargs["name"] == "test-box"
    assert kwargs["gpu"] == "T4"
    assert kwargs["transport"] == "cloudflared"
    assert kwargs["max_hours"] == 0.5
    assert kwargs["idle_mins"] == 5
    assert kwargs["boot_timeout"] == 60
    assert kwargs["install_rex"] is False


def test_kaggle_spawn_rejects_invalid_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box("kaggle"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, ["kaggle", "spawn", "test-box", "--gpu", "H100"])
    assert result.exit_code == 1, result.output
    spawn.assert_not_called()


def test_colab_spawn_high_mem(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box())
    monkeypatch.setattr(cli, "spawn_colab", spawn)
    result = runner.invoke(cli.app, ["colab", "spawn", "test-box", "--high-mem"])
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs["high_mem"] is True


def test_kaggle_spawn_high_mem_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box("kaggle"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, ["kaggle", "spawn", "test-box", "--high-mem", "--gpu", "T4"])
    assert result.exit_code == 0, result.output
    assert "--high-mem" in result.stderr
    spawn.assert_called_once()


def test_kaggle_spawn_high_mem_note_precedes_invalid_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box("kaggle"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, ["kaggle", "spawn", "test-box", "--high-mem", "--gpu", "H100"])
    assert result.exit_code == 1, result.output
    assert "--high-mem applies to Colab only" in result.stderr
    assert "Invalid --gpu" in result.stderr
    spawn.assert_not_called()


def test_colab_spawn_hours_note_precedes_invalid_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=box())
    monkeypatch.setattr(cli, "spawn_colab", spawn)
    result = runner.invoke(cli.app, ["colab", "spawn", "test-box", "--hours", "2", "--gpu", "BOGUS"])
    assert result.exit_code == 1, result.output
    assert "apply to Kaggle and Lightning only" in result.stderr
    assert "Invalid --gpu" in result.stderr
    spawn.assert_not_called()


@pytest.mark.parametrize(
    ("args", "argv"),
    [
        (["box", "rex", "mybox"], ["/bin/rex", "-S", "mybox", "ls"]),
        (["box", "rex", "mybox", "pwd"], ["/bin/rex", "-S", "mybox", "pwd"]),
    ],
)
def test_box_rex_argv(args: list[str], argv: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    execv = Mock()
    monkeypatch.setattr(cli, "require_rex_binary", Mock(return_value="/bin/rex"))
    monkeypatch.setattr(cli.os, "execv", execv)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    execv.assert_called_once_with("/bin/rex", argv)


def test_colab_gpus_canonical() -> None:
    result = runner.invoke(cli.app, ["colab", "gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert {row["provider"] for row in rows} == {"colab"}


def test_colab_usage_canonical(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_query_colab_usage", Mock(return_value=([("Balance", "10")], None)))
    monkeypatch.setattr(
        cli, "_query_kaggle_quota", Mock(side_effect=AssertionError("kaggle must not be queried"))
    )
    result = runner.invoke(cli.app, ["colab", "usage"])
    assert result.exit_code == 0, result.output
    assert "Google Colab Usage" in result.stdout


def test_hidden_aliases_absent_from_top_help() -> None:
    result = runner.invoke(cli.app, ["--help"])
    assert result.exit_code == 0, result.output
    assert not re.search(r"^\s*│\s+(up|ls|stop|logs|prune|gpus|ssh|rex)\s", result.stdout, re.MULTILINE)
