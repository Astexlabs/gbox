"""CLI coverage for the Lightning AI provider."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from gbox import cli, config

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


def write_config(**overrides: object) -> None:
    cli.CONFIG_FILE.write_text(json.dumps(overrides), encoding="utf-8")


def lightning_box(accelerator: str = "CPU") -> config.BoxRecord:
    return config.BoxRecord(
        name="test-box",
        provider="lightning",
        accelerator=accelerator,
        transport="lightning",
        ssh_host="test-box",
        rex_endpoints=["ssh://test-box"],
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        lightning_teamspace="owner/teamspace",
    )


def test_lightning_commands_in_help() -> None:
    result = runner.invoke(cli.app, ["--help"])
    assert result.exit_code == 0, result.output
    assert "lightning" in result.stdout
    provider_help = runner.invoke(cli.app, ["lightning", "--help"])
    assert provider_help.exit_code == 0, provider_help.output
    for command in ("spawn", "gpus", "usage"):
        assert command in provider_help.stdout
    spawn_help = runner.invoke(cli.app, ["lightning", "spawn", "--help"])
    assert spawn_help.exit_code == 0, spawn_help.output
    assert "--vcpu" in spawn_help.stdout
    assert "--interruptible" in spawn_help.stdout
    assert "--gpu" in spawn_help.stdout


def test_lightning_gpus_json_has_vcpu_first_and_defaults() -> None:
    result = runner.invoke(cli.app, ["lightning", "gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert {row["provider"] for row in rows} == {"lightning"}
    assert rows[0]["kind"] == "vcpu"
    by_key = {(row["provider"], row["type"]): row for row in rows}
    assert by_key[("lightning", "CPU")]["is_default"] is True
    assert by_key[("lightning", "CPU")]["note"] == "4 vCPU"
    assert by_key[("lightning", "CPU")]["flag"] == "--vcpu"
    assert by_key[("lightning", "CPU_SMALL")]["example"] == "gbox lightning spawn --vcpu 2"
    assert by_key[("lightning", "H100_X_2")]["kind"] == "gpu"
    assert by_key[("lightning", "H100_X_2")]["flag"] == "--gpu"
    assert by_key[("lightning", "H100_X_2")]["is_default"] is False
    assert "1" not in {row["type"] for row in rows}


def test_lightning_gpus_table_and_footer() -> None:
    result = runner.invoke(cli.app, ["lightning", "gpus"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "vCPU" in result.stdout
    assert "`gbox lightning spawn`" in result.stdout
    assert "gbox lightning spawn --vcpu 4" in result.stdout


def test_lightning_gpus_warns_for_invalid_default_machine() -> None:
    write_config(default_lightning_machine="bogus")
    result = runner.invoke(cli.app, ["lightning", "gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert not any(row["is_default"] for row in rows)
    assert "default_lightning_machine 'bogus'" in result.stderr


def test_lightning_gpus_default_machine_alias_canonicalizes() -> None:
    write_config(default_lightning_machine="H100X2")
    result = runner.invoke(cli.app, ["lightning", "gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    defaults = [row for row in rows if row["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["type"] == "H100_X_2"


def test_lightning_spawn_vcpu_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    record = lightning_box("CPU_X_8")
    record.idle_mins = 15
    spawn = Mock(return_value=record)
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(
        cli.app,
        [
            "lightning",
            "spawn",
            "test-box",
            "--vcpu",
            "8",
            "--interruptible",
            "--no-rex",
            "--idle-mins",
            "15",
            "--timeout",
            "42",
            "--hours",
            "2",
        ],
        env={"COLUMNS": "250"},
    )
    assert result.exit_code == 0, result.output
    kwargs = spawn.call_args.kwargs
    assert kwargs["name"] == "test-box"
    assert kwargs["gpu"] is None
    assert kwargs["vcpu"] == "8"
    assert kwargs["interruptible"] is True
    assert kwargs["install_rex"] is False
    assert kwargs["idle_mins"] == 15
    assert kwargs["max_hours"] == 2.0
    assert kwargs["boot_timeout"] == 42
    assert kwargs["transport"] == "auto"
    assert "Box ready:" in result.stdout
    assert "gbox lightning spawn" in result.stdout
    assert "Auto-sleep" in result.stdout


def test_lightning_spawn_defaults_to_cpu_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=lightning_box("CPU"))
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(cli.app, ["lightning", "spawn", "test-box"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    kwargs = spawn.call_args.kwargs
    assert kwargs["gpu"] == "CPU"
    assert kwargs["vcpu"] is None
    assert kwargs["idle_mins"] is None
    assert kwargs["max_hours"] is None
    assert kwargs["boot_timeout"] == 600
    assert kwargs["interruptible"] is False


def test_lightning_spawn_uses_configured_default_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    write_config(default_lightning_machine="H100_X_2")
    spawn = Mock(return_value=lightning_box("H100_X_2"))
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(cli.app, ["lightning", "spawn", "test-box"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs["gpu"] == "H100_X_2"


def test_lightning_spawn_gpu_and_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=lightning_box("H100_X_2"))
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(
        cli.app,
        ["lightning", "spawn", "test-box", "--gpu", "H100X2", "--transport", "lightning"],
    )
    assert result.exit_code == 0, result.output
    kwargs = spawn.call_args.kwargs
    assert kwargs["gpu"] == "H100X2"
    assert kwargs["vcpu"] is None
    assert kwargs["transport"] == "lightning"


def test_lightning_spawn_auto_name_uses_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_spawn(**kwargs: object) -> config.BoxRecord:
        captured.update(kwargs)
        return lightning_box("CPU_X_8")

    monkeypatch.setattr(cli, "spawn_lightning", fake_spawn)
    result = runner.invoke(cli.app, ["lightning", "spawn", "--vcpu", "8"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert str(captured["name"]).startswith("lightning-cpu-x-8-")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--vcpu", "3"], "Invalid --vcpu"),
        (["--vcpu", "abc"], "Invalid --vcpu"),
        (["--vcpu", "4", "--gpu", "H100"], "Specify either"),
        (["--tpu", "v5e1"], "--tpu is not supported"),
        (["--transport", "cloudflared"], "Invalid --transport"),
        (["--transport", "tailscale"], "Invalid --transport"),
        (["--gpu", "P100"], "Invalid --gpu"),
    ],
)
def test_lightning_spawn_validates_before_provider(
    args: list[str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = Mock(side_effect=AssertionError("provider prerequisites were reached"))
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(cli.app, ["lightning", "spawn", "test-box", *args])
    assert result.exit_code == 1, result.output
    assert message in result.stderr
    spawn.assert_not_called()


@pytest.mark.parametrize("provider", ["colab", "kaggle"])
def test_other_providers_reject_lightning_transport(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, f"spawn_{provider}", Mock(side_effect=AssertionError))
    result = runner.invoke(cli.app, ["up", provider, "test-box", "--transport", "lightning"])
    assert result.exit_code == 1, result.output
    assert "Invalid --transport" in result.stderr


def test_other_providers_warn_for_lightning_only_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "spawn_colab", Mock(return_value=config.BoxRecord("test-box", "colab", "T4", "colab", "test-box")))
    result = runner.invoke(
        cli.app,
        ["colab", "spawn", "test-box", "--vcpu", "4", "--interruptible"],
    )
    assert result.exit_code == 0, result.output
    assert "--vcpu and --interruptible apply to Lightning only" in result.stderr


def test_lightning_high_mem_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(return_value=lightning_box("CPU"))
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(cli.app, ["lightning", "spawn", "test-box", "--high-mem"])
    assert result.exit_code == 0, result.output
    assert "--high-mem applies to Colab only" in result.stderr
    spawn.assert_called_once()


def test_lightning_spawn_rolls_back_when_registry_write_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    record = lightning_box("CPU")
    stop = Mock(return_value=(True, ""))
    monkeypatch.setattr(cli, "spawn_lightning", Mock(return_value=record))
    monkeypatch.setattr(cli, "stop_lightning", stop)
    monkeypatch.setattr(cli, "upsert_box", Mock(side_effect=PermissionError("read-only registry")))
    result = runner.invoke(cli.app, ["lightning", "spawn", "test-box"])
    assert result.exit_code == 1, result.output
    assert "Could not save box state" in result.stderr
    stop.assert_called_once_with(record)


def test_lightning_log_and_rm(monkeypatch: pytest.MonkeyPatch) -> None:
    record = lightning_box("CPU")
    cli.upsert_box(record)
    monkeypatch.setattr(cli, "fetch_lightning_logs", Mock(return_value="studio-status-json"))
    monkeypatch.setattr(cli, "stop_lightning", Mock(return_value=(True, "")))

    logged = runner.invoke(cli.app, ["box", "log", record.name])
    assert logged.exit_code == 0, logged.output
    assert "studio-status-json" in logged.stdout

    removed = runner.invoke(cli.app, ["box", "rm", record.name])
    assert removed.exit_code == 0, removed.output
    assert cli.load_boxes() == {}


def test_lightning_usage_renders_studios_and_credits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli,
        "_query_lightning_usage",
        Mock(
            return_value={
                "studios": [
                    {
                        "name": "litbox",
                        "status": "running",
                        "machine": "cpu-4",
                        "auto_sleep": True,
                        "auto_sleep_time": 1800,
                        "teamspace": "p1",
                    }
                ],
                "studios_error": None,
                "credits": [
                    {
                        "period_start": "2026-12-01T00:00:00Z",
                        "period_end": "2026-12-31T23:59:59Z",
                        "total_credits_purchased": 20.0,
                        "total_credits_remaining": 12.5,
                    }
                ],
                "credits_error": None,
            }
        ),
    )
    monkeypatch.setattr(cli, "_query_colab_usage", Mock(side_effect=AssertionError("colab must not be queried")))
    monkeypatch.setattr(cli, "_query_kaggle_quota", Mock(side_effect=AssertionError("kaggle must not be queried")))
    result = runner.invoke(cli.app, ["lightning", "usage"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "Lightning AI Studios" in result.stdout
    assert "litbox" in result.stdout
    assert "cpu-4" in result.stdout
    assert "30m" in result.stdout
    assert "Lightning AI Monthly Credits" in result.stdout
    assert "12.5" in result.stdout


def test_lightning_usage_renders_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli,
        "_query_lightning_usage",
        Mock(
            return_value={
                "studios": [],
                "studios_error": "not logged in",
                "credits": [],
                "credits_error": "no organization",
            }
        ),
    )
    result = runner.invoke(cli.app, ["usage", "lightning"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "not logged in" in result.stdout
    assert "no organization" in result.stdout


@pytest.mark.parametrize("value", ["H100", "CPU_X_8", "h100x2", "CPU"])
def test_config_set_lightning_machine_valid(value: str) -> None:
    result = runner.invoke(cli.app, ["config", "set", "default_lightning_machine", value])
    assert result.exit_code == 0, result.output
    assert cli.load_config().default_lightning_machine == value


@pytest.mark.parametrize("value", ["bogus", "", "P100"])
def test_config_set_lightning_machine_invalid(value: str) -> None:
    result = runner.invoke(cli.app, ["config", "set", "default_lightning_machine", "--", value])
    assert result.exit_code == 1, result.output
    assert "default_lightning_machine" in result.stderr
    assert not cli.CONFIG_FILE.exists()


@pytest.mark.parametrize("value", ["owner/teamspace", "teamspace", "a.b/c-d"])
def test_config_set_lightning_teamspace_valid(value: str) -> None:
    result = runner.invoke(cli.app, ["config", "set", "lightning_teamspace", value])
    assert result.exit_code == 0, result.output
    assert cli.load_config().lightning_teamspace == value


@pytest.mark.parametrize("value", ["", "-bad", "owner/team space", "a/b/c", "owner/"])
def test_config_set_lightning_teamspace_invalid(value: str) -> None:
    result = runner.invoke(cli.app, ["config", "set", "lightning_teamspace", "--", value])
    assert result.exit_code == 1, result.output
    assert "lightning_teamspace" in result.stderr
    assert not cli.CONFIG_FILE.exists()


def test_config_unset_lightning_keys() -> None:
    for key, value in (
        ("lightning_teamspace", "owner/teamspace"),
        ("default_lightning_machine", "H100"),
    ):
        result = runner.invoke(cli.app, ["config", "set", key, value])
        assert result.exit_code == 0, result.output
        result = runner.invoke(cli.app, ["config", "unset", key])
        assert result.exit_code == 0, result.output
        assert getattr(cli.load_config(), key) == getattr(config.GboxConfig(), key)


def test_doctor_reports_lightning_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "find_rex_binary", lambda: None)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(cli, "lightning_version", lambda: "lightning 2026.12.14")
    monkeypatch.setattr(cli, "lightning_auth_status", lambda: (True, "User alice · Source login"))
    monkeypatch.setattr(cli, "lightning_ssh_key_ready", lambda: True)
    result = runner.invoke(cli.app, ["doctor"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "Lightning CLI" in result.stdout
    assert "lightning 2026.12.14" in result.stdout
    assert "User alice" in result.stdout


def test_doctor_reports_lightning_auth_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "find_rex_binary", lambda: None)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(cli, "lightning_version", lambda: "lightning 2026.12.14")
    monkeypatch.setattr(cli, "lightning_auth_status", lambda: (False, "not logged in"))
    monkeypatch.setattr(cli, "lightning_ssh_key_ready", lambda: False)
    result = runner.invoke(cli.app, ["doctor"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "WARN" in result.stdout
    assert "not logged in" in result.stdout


def test_doctor_reports_lightning_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "find_rex_binary", lambda: None)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    result = runner.invoke(cli.app, ["doctor"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "MISSING" in result.stdout
    assert "brew install lightning-ai/tap/lightning" in result.stdout


def test_lightning_spawn_ignores_incompatible_global_default_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config(default_transport="tailscale")
    spawn = Mock(return_value=lightning_box("CPU"))
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(cli.app, ["lightning", "spawn", "test-box"])
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs["transport"] == "auto"


def test_prune_keeps_lightning_record_when_remote_stop_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = lightning_box("CPU")
    cli.upsert_box(record)
    monkeypatch.setattr(cli, "probe_ssh", Mock(return_value=(False, "unreachable")))
    monkeypatch.setattr(cli, "stop_lightning", Mock(return_value=(False, "network unreachable")))
    result = runner.invoke(cli.app, ["box", "prune", "--yes"], env={"COLUMNS": "250"})
    assert result.exit_code == 1, result.output
    assert "Remote stop failed" in result.stderr
    assert "network unreachable" in result.stderr
    assert cli.load_boxes() == {record.name: record}


def test_prune_removes_lightning_record_when_remote_stop_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = lightning_box("CPU")
    cli.upsert_box(record)
    monkeypatch.setattr(cli, "probe_ssh", Mock(return_value=(False, "unreachable")))
    monkeypatch.setattr(cli, "stop_lightning", Mock(return_value=(True, "")))
    result = runner.invoke(cli.app, ["box", "prune", "--yes"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "Pruned" in result.stdout
    assert cli.load_boxes() == {}


def test_usage_lightning_missing_credit_fields_render_dash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cli,
        "_query_lightning_usage",
        Mock(
            return_value={
                "studios": [],
                "studios_error": None,
                "credits": [{"period_start": "2026-12-01T00:00:00Z"}],
                "credits_error": None,
            }
        ),
    )
    result = runner.invoke(cli.app, ["usage", "lightning"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "2026-12-01" in result.stdout
    assert "None" not in result.stdout


def test_config_set_ssh_key_rejects_injection() -> None:
    result = runner.invoke(
        cli.app,
        ["config", "set", "ssh_key", '/tmp/key"\n  ProxyCommand touch /tmp/pwned\n  #'],
    )
    assert result.exit_code == 1, result.output
    assert "ssh_key" in result.stderr
    assert not cli.CONFIG_FILE.exists()


def test_colab_spawn_falls_back_from_lightning_default_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config(default_transport="lightning")
    spawn = Mock(return_value=config.BoxRecord("test-box", "colab", "T4", "colab", "test-box"))
    monkeypatch.setattr(cli, "spawn_colab", spawn)
    result = runner.invoke(cli.app, ["colab", "spawn", "test-box"])
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs["transport"] == "auto"


def test_kaggle_spawn_falls_back_from_colab_default_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_config(default_transport="colab")
    spawn = Mock(return_value=config.BoxRecord("test-box", "kaggle", "T4", "cloudflared", "test-box"))
    monkeypatch.setattr(cli, "spawn_kaggle", spawn)
    result = runner.invoke(cli.app, ["kaggle", "spawn", "test-box"])
    assert result.exit_code == 0, result.output
    assert spawn.call_args.kwargs["transport"] == "auto"


def test_lightning_log_escapes_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    record = lightning_box("CPU")
    cli.upsert_box(record)
    monkeypatch.setattr(cli, "fetch_lightning_logs", Mock(return_value="[bold red]not markup"))
    result = runner.invoke(cli.app, ["box", "log", "test-box"])
    assert result.exit_code == 0, result.output
    assert "[bold red]not markup" in result.stdout


def test_lightning_gpus_catalog_includes_cli_alias_names() -> None:
    result = runner.invoke(cli.app, ["lightning", "gpus", "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    by_key = {(row["provider"], row["type"]): row for row in rows}
    assert by_key[("lightning", "CPU_X_2")]["accelerator"] == "CPU_SMALL"
    assert by_key[("lightning", "CPU_X_2")]["flag"] == "--gpu"
    assert by_key[("lightning", "CPU_X_4")]["accelerator"] == "CPU"
    assert "alias of" in by_key[("lightning", "CPU_X_2")]["note"]


def test_lightning_spawn_rejects_sub_second_hours(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = Mock(side_effect=AssertionError("provider prerequisites were reached"))
    monkeypatch.setattr(cli, "spawn_lightning", spawn)
    result = runner.invoke(cli.app, ["lightning", "spawn", "test-box", "--hours", "0.0001"])
    assert result.exit_code == 1, result.output
    assert "at least 1 second" in result.stderr
    spawn.assert_not_called()


def test_lightning_force_rm_cleans_local_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    record = lightning_box("CPU")
    cli.upsert_box(record)
    cleanup = Mock()
    monkeypatch.setattr(cli, "stop_lightning", Mock(return_value=(False, "network down")))
    monkeypatch.setattr(cli, "cleanup_lightning_local", cleanup)
    result = runner.invoke(cli.app, ["box", "rm", "--force", record.name])
    assert result.exit_code == 0, result.output
    assert "Force-removed" in result.stdout
    cleanup.assert_called_once_with(record)
    assert cli.load_boxes() == {}


def test_lightning_help_mentions_hours_and_aliases() -> None:
    result = runner.invoke(cli.app, ["lightning", "spawn", "--help"])
    assert result.exit_code == 0, result.output
    assert "--hours" in result.stdout
    assert ":N" in result.stdout or "_X_N" in result.stdout


def test_print_error_preserves_newlines(capsys: pytest.CaptureFixture[str]) -> None:
    cli._print_error("line one\n\x1b[31mline two\x1b[0m")
    captured = capsys.readouterr()
    assert "line one\nline two" in captured.err
    assert "\x1b" not in captured.err


def test_lightning_usage_renders_activity_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli,
        "_query_lightning_usage",
        Mock(
            return_value={
                "studios": [],
                "studios_error": None,
                "credits": [],
                "credits_error": None,
                "activity": {
                    "org": "astexlabs-org",
                    "period_start": "2026-12-01T00:00:00Z",
                    "total_cost": 0.0,
                    "total_saved_cost": 0.02004,
                    "has_more": True,
                    "usage": [
                        {
                            "resource_name": "gbox-e2e-cpu4",
                            "resource_type": "lightning_code",
                            "billed_time_seconds": 264.0,
                            "cost": 0.0,
                            "saved_cost": 0.02004,
                        }
                    ],
                },
            }
        ),
    )
    result = runner.invoke(cli.app, ["lightning", "usage"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    flat = " ".join(result.stdout.split())
    assert "Lightning AI Billing Activity (astexlabs-org, since 2026-12-01)" in flat
    assert "gbox-e2e-cpu4" in result.stdout
    assert "4m 24s" in result.stdout
    assert "$0.00" in result.stdout
    assert "$0.02" in result.stdout
    assert "Total" in result.stdout
    assert "first page" in result.stdout


def test_lightning_usage_renders_empty_activity_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli,
        "_query_lightning_usage",
        Mock(
            return_value={
                "studios": [],
                "studios_error": None,
                "credits": [],
                "credits_error": None,
                "activity": {
                    "org": "acme",
                    "period_start": "2026-12-01T00:00:00Z",
                    "total_cost": 0.0,
                    "total_saved_cost": 0.0,
                    "has_more": False,
                    "usage": [],
                },
            }
        ),
    )
    result = runner.invoke(cli.app, ["lightning", "usage"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "No activity this month" in result.stdout
    assert "Total" in result.stdout


def test_lightning_and_box_lifecycle_commands_in_help() -> None:
    lit_help = runner.invoke(cli.app, ["lightning", "--help"])
    assert lit_help.exit_code == 0, lit_help.output
    for cmd in ("spawn", "clone", "sleep", "start", "switch", "attach", "gpus", "usage"):
        assert cmd in lit_help.stdout
    box_help = runner.invoke(cli.app, ["box", "--help"])
    assert box_help.exit_code == 0, box_help.output
    for cmd in ("ls", "clone", "sleep", "start", "switch", "ssh", "rex", "log", "prune", "rm"):
        assert cmd in box_help.stdout


def test_lightning_clone_cli_wires_args_and_saves_record(monkeypatch: pytest.MonkeyPatch) -> None:
    src = lightning_box("CPU")
    cli.upsert_box(src)
    cloned = config.BoxRecord(
        name="worker-1",
        provider="lightning",
        accelerator="CPU_X_8",
        transport="lightning",
        ssh_host="worker-1",
        rex_endpoints=["ssh://worker-1"],
        lightning_studio_id="01kr99cloneid0000000000000",
        lightning_teamspace="owner/teamspace",
        cloned_from="test-box",
    )
    clone_mock = Mock(return_value=cloned)
    monkeypatch.setattr(cli, "clone_lightning", clone_mock)
    result = runner.invoke(
        cli.app,
        ["lightning", "clone", "test-box", "worker-1", "--vcpu", "8", "--idle-mins", "25"],
        env={"COLUMNS": "250"},
    )
    assert result.exit_code == 0, result.output
    kwargs = clone_mock.call_args.kwargs
    assert kwargs["source_name"] == "test-box"
    assert kwargs["dest_name"] == "worker-1"
    assert kwargs["vcpu"] == "8"
    assert kwargs["idle_mins"] == 25
    assert kwargs["source_record"] == src
    assert "worker-1" in cli.load_boxes()
    assert "Cloned from" in result.stdout


def test_box_clone_rejects_non_lightning_source() -> None:
    colab_rec = config.BoxRecord(
        name="colab-1",
        provider="colab",
        accelerator="T4",
        transport="colab",
        ssh_host="colab-1",
    )
    cli.upsert_box(colab_rec)
    result = runner.invoke(cli.app, ["box", "clone", "colab-1", "colab-2"])
    assert result.exit_code == 1
    assert "Lightning AI" in result.output


def test_box_sleep_and_start_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = lightning_box("CPU")
    cli.upsert_box(rec)
    sleep_mock = Mock(return_value=(True, ""))
    monkeypatch.setattr(cli, "sleep_lightning", sleep_mock)
    res_sleep = runner.invoke(cli.app, ["box", "sleep", "test-box"], env={"COLUMNS": "250"})
    assert res_sleep.exit_code == 0, res_sleep.output
    assert "Slept 'test-box'" in res_sleep.stdout
    assert "test-box" in cli.load_boxes()

    woken = lightning_box("CPU_X_8")
    start_mock = Mock(return_value=woken)
    monkeypatch.setattr(cli, "start_lightning", start_mock)
    res_start = runner.invoke(
        cli.app,
        ["box", "start", "test-box", "--vcpu", "8"],
        env={"COLUMNS": "250"},
    )
    assert res_start.exit_code == 0, res_start.output
    assert start_mock.call_args.kwargs["vcpu"] == "8"
    assert cli.load_boxes()["test-box"].accelerator == "CPU_X_8"


def test_lightning_switch_and_attach_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = lightning_box("CPU")
    cli.upsert_box(rec)
    switched = lightning_box("CPU_X_16")
    switch_mock = Mock(return_value=switched)
    monkeypatch.setattr(cli, "switch_lightning_machine", switch_mock)
    res_switch = runner.invoke(
        cli.app,
        ["lightning", "switch", "test-box", "--vcpu", "16"],
        env={"COLUMNS": "250"},
    )
    assert res_switch.exit_code == 0, res_switch.output
    assert cli.load_boxes()["test-box"].accelerator == "CPU_X_16"

    attached = config.BoxRecord(
        name="adopted-box",
        provider="lightning",
        accelerator="CPU",
        transport="lightning",
        ssh_host="adopted-box",
        rex_endpoints=["ssh://adopted-box"],
        lightning_studio_id="01adopted00000000000000000",
        lightning_teamspace="owner/teamspace",
    )
    attach_mock = Mock(return_value=attached)
    monkeypatch.setattr(cli, "attach_lightning", attach_mock)
    res_attach = runner.invoke(
        cli.app,
        ["lightning", "attach", "adopted-box", "--no-start"],
        env={"COLUMNS": "250"},
    )
    assert res_attach.exit_code == 0, res_attach.output
    assert attach_mock.call_args.kwargs["start_if_stopped"] is False
    assert "adopted-box" in cli.load_boxes()


def test_prune_preserves_sleeping_lightning_studio(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = lightning_box("CPU")
    cli.upsert_box(rec)
    stop_mock = Mock(return_value=(True, ""))
    probe_mock = Mock(return_value=(False, "unreachable"))
    monkeypatch.setattr(
        cli,
        "get_lightning_studio_status",
        Mock(return_value={"state": "sleeping", "raw_status": "Stopped", "machine": "CPU", "detail": ""}),
    )
    monkeypatch.setattr(cli, "stop_lightning", stop_mock)
    monkeypatch.setattr(cli, "probe_ssh", probe_mock)

    result = runner.invoke(cli.app, ["box", "prune", "--yes"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "Sleeping:" in result.stdout
    assert "Nothing to prune" in result.stdout
    stop_mock.assert_not_called()
    probe_mock.assert_not_called()
    assert "test-box" in cli.load_boxes()


def test_box_ls_check_shows_sleeping_lightning_status(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = lightning_box("CPU")
    cli.upsert_box(rec)
    monkeypatch.setattr(cli, "check_hosts", Mock(return_value={"hosts": []}))
    monkeypatch.setattr(
        cli,
        "get_lightning_studio_status",
        Mock(return_value={"state": "sleeping", "raw_status": "Stopped", "machine": "CPU", "detail": ""}),
    )
    result = runner.invoke(cli.app, ["box", "ls", "--check"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "sleeping" in result.stdout


def test_doctor_lists_teamspace_choices_and_browser_ssh_key_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "find_rex_binary", lambda: None)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/lightning" if name == "lightning" else None)
    monkeypatch.setattr(cli, "lightning_version", lambda: "lightning 2026.12.23")
    monkeypatch.setattr(cli, "lightning_auth_status", lambda: (True, "User alice · Source login (keychain)"))
    monkeypatch.setattr(cli, "list_lightning_teamspaces", lambda: ["org/ts1", "org/ts2"])
    monkeypatch.setattr(cli, "lightning_ssh_key_ready", lambda *_a: True)
    result = runner.invoke(cli.app, ["doctor"], env={"COLUMNS": "300"})
    assert result.exit_code == 0, result.output
    assert "org/ts1" in result.stdout
    assert "org/ts2" in result.stdout
    assert "lightning.ai/settings/keys" in result.stdout
