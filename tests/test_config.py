"""Tests for gbox config and box state persistence."""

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
