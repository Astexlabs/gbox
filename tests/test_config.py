"""Tests for gbox config and box state persistence."""

import json
from pathlib import Path

import pytest

from gbox.config import (
    BoxRecord,
    GboxConfig,
    generate_box_name,
    load_boxes,
    load_config,
    remove_box,
    save_config,
    upsert_box,
    validate_box_name,
)


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg = GboxConfig(
        ssh_key="~/.ssh/custom_key",
        tailscale_auth_key="tskey-auth-secret",
        rex_channel="preview",
    )
    save_config(cfg, cfg_file)
    loaded = load_config(cfg_file)
    assert loaded.ssh_key == "~/.ssh/custom_key"
    assert loaded.tailscale_auth_key == "tskey-auth-secret"
    assert (cfg_file.stat().st_mode & 0o777) == 0o600


def test_boxes_roundtrip(tmp_path: Path) -> None:
    boxes_file = tmp_path / "boxes.json"
    rec = BoxRecord(
        name="colab-t4-1a2b",
        provider="colab",
        accelerator="T4",
        transport="colab",
        ssh_host="colab-t4-1a2b",
        rex_endpoints=["ssh://colab-t4-1a2b"],
        colab_session="colab-t4-1a2b",
    )
    upsert_box(rec, boxes_file)
    all_boxes = load_boxes(boxes_file)
    assert "colab-t4-1a2b" in all_boxes
    assert all_boxes["colab-t4-1a2b"].accelerator == "T4"

    removed = remove_box("colab-t4-1a2b", boxes_file)
    assert removed is not None
    assert load_boxes(boxes_file) == {}


def test_box_name_validation_and_generation() -> None:
    assert validate_box_name("My-Box-1") == "my-box-1"
    with pytest.raises(ValueError):
        validate_box_name("bad name!")
    with pytest.raises(ValueError):
        validate_box_name("-leading")

    gen = generate_box_name("kaggle", "NvidiaTeslaT4")
    assert gen.startswith("kaggle-t4-")
    assert validate_box_name(gen) == gen


@pytest.mark.parametrize("raw", [b"[]", b"null", b"123", b'"string"', b"false", b"{", b"\xff"])
@pytest.mark.parametrize(
    ("filename", "load", "expected"),
    [("config.json", load_config, GboxConfig()), ("boxes.json", load_boxes, {})],
)
def test_invalid_state_root_is_backed_up(
    raw: bytes, filename: str, load, expected, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    state_file = tmp_path / filename
    state_file.write_bytes(raw)

    assert load(state_file) == expected
    assert "expected a JSON object" in capsys.readouterr().err
    backup, = tmp_path.glob(f"{state_file.stem}.corrupt.*")
    assert backup.read_bytes() == raw
    assert backup.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("channel", [None, 1, [], {}, True, "bad channel"])
def test_config_recovers_individual_invalid_fields(
    channel: object, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    config_file = tmp_path / "config.json"
    raw = {"rex_channel": channel, "ssh_key": [], "default_kaggle_idle_mins": True, "default_colab_gpu": "L4"}
    config_file.write_text(json.dumps(raw))

    assert load_config(config_file) == GboxConfig(default_colab_gpu="L4")
    warning = capsys.readouterr().err
    for field in ("rex_channel", "ssh_key", "default_kaggle_idle_mins"):
        assert field in warning
    backup, = tmp_path.glob("config.corrupt.*")
    assert json.loads(backup.read_bytes()) == raw


@pytest.mark.parametrize("value", [None, [], 23, "box", False])
def test_record_rejects_non_object(value: object) -> None:
    with pytest.raises(ValueError, match="expected a JSON object"):
        BoxRecord.from_dict(value)


def test_registry_skips_and_warns_on_invalid_records(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    boxes_file = tmp_path / "boxes.json"
    good = BoxRecord("good", "colab", "T4", "colab", "good")
    fields = {
        "name": True,
        "ssh_host": [],
        "created_at": 123,
        "rex_endpoints": {"ssh": "ssh://good"},
        "provider": [],
        "accelerator": 42,
        "transport": {},
        "rex_enabled": "true",
        "idle_mins": False,
        "max_hours": "NaN",
    }
    records = {f"bad-{field}": {**good.to_dict(), field: value} for field, value in fields.items()}
    records["bad-endpoint-item"] = {**good.to_dict(), "rex_endpoints": [None]}
    records["bad-record-root"] = None
    raw = {"outdated-index": good.to_dict(), **records, "duplicate": good.to_dict()}
    boxes_file.write_text(json.dumps(raw))

    assert load_boxes(boxes_file) == {"good": good}
    warning = capsys.readouterr().err
    for name in [*records, "duplicate"]:
        assert f"skipping invalid box record {name!r}" in warning
    backup, = tmp_path.glob("boxes.corrupt.*")
    assert json.loads(backup.read_bytes()) == raw


def test_box_record_cloned_from_validation_and_roundtrip() -> None:
    rec = BoxRecord(
        name="worker-1",
        provider="lightning",
        accelerator="CPU_X_8",
        transport="lightning",
        ssh_host="worker-1",
        lightning_studio_id="01kr17az4bhtfcvpq0k1n0y93b",
        cloned_from="golden-vcpu",
    )
    restored = BoxRecord.from_dict(rec.to_dict())
    assert restored == rec
    assert restored.cloned_from == "golden-vcpu"

    for bad in ("-flag", " --flag", "bad\x00name", "bad\x85name", "bad\nname"):
        with pytest.raises(ValueError):
            BoxRecord.from_dict({**rec.to_dict(), "cloned_from": bad})
