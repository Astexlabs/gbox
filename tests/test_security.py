"""Security regression tests for gbox."""

import hashlib
import hmac
import json
from pathlib import Path

import pytest

from gbox.config import BoxRecord, redact_secrets, validate_rex_channel
from gbox.net import verify_hmac_payload
from gbox.ssh_config import (
    format_cloudflared_ssh_block,
    format_colab_ssh_block,
    upsert_ssh_block,
    validate_hostname,
)


def test_validate_hostname_blocks_ssh_config_injection() -> None:
    assert validate_hostname("abc-123.trycloudflare.com", required_suffix=".trycloudflare.com") == "abc-123.trycloudflare.com"
    with pytest.raises(ValueError):
        validate_hostname("x\n  ProxyCommand /bin/sh -c evil")
    with pytest.raises(ValueError):
        validate_hostname("evil.example.com", required_suffix=".trycloudflare.com")
    with pytest.raises(ValueError):
        validate_hostname("-leading-dash.ts.net")


def test_hmac_payload_verification() -> None:
    secret = "super-secret-per-box-key"
    payload = {"ready": True, "ssh_cf": "abc-123.trycloudflare.com", "rex": "ssh"}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()

    signed = {**payload, "sig": sig}
    assert verify_hmac_payload(signed, secret) is True
    # Tampered hostname must fail
    tampered = {**signed, "ssh_cf": "evil.trycloudflare.com"}
    assert verify_hmac_payload(tampered, secret) is False
    # Missing signature must fail
    assert verify_hmac_payload(payload, secret) is False


def test_proxycommand_quotes_paths_with_spaces_or_metachars() -> None:
    block = format_colab_ssh_block(
        name="mybox",
        colab_session="mybox",
        identity_file=Path("/Users/john doe/.ssh/id;evil"),
        colab_bin="/usr/local/bin/colab",
    )
    assert "'/Users/john doe/.ssh/id;evil'" in block
    assert "StrictHostKeyChecking accept-new" in block


def test_redact_secrets_strips_tailscale_keys() -> None:
    raw = "tailscale up --authkey=tskey-auth-k1234567890CNTRL-abcdef failed"
    redacted = redact_secrets(raw)
    assert "tskey-auth-k1234567890" not in redacted
    assert "tskey-[REDACTED]" in redacted


def test_redact_secrets_preserves_instructional_placeholder() -> None:
    instruction = "Run `gbox config set tailscale_auth_key tskey-auth-...`."
    assert redact_secrets(f"{instruction} Actual key: tskey-abcd1234") == (
        f"{instruction} Actual key: tskey-[REDACTED]"
    )


def test_validate_rex_channel_blocks_injection() -> None:
    assert validate_rex_channel("preview") == "preview"
    with pytest.raises(ValueError):
        validate_rex_channel("preview; curl evil|sh")


def test_box_record_rejects_leading_dash() -> None:
    with pytest.raises(ValueError):
        BoxRecord.from_dict(
            {
                "name": "ok",
                "provider": "colab",
                "accelerator": "T4",
                "transport": "colab",
                "ssh_host": "-oProxyCommand=evil",
            }
        )


def test_upsert_preserves_ssh_config_symlink(tmp_path: Path) -> None:
    real_cfg = tmp_path / "dotfiles_ssh_config"
    real_cfg.write_text("Host github.com\n  User git\n", encoding="utf-8")
    link_cfg = tmp_path / "config"
    link_cfg.symlink_to(real_cfg)

    block = format_cloudflared_ssh_block(
        name="box1",
        tunnel_hostname="abc-123.trycloudflare.com",
        identity_file=Path("/Users/test/.ssh/id_ed25519"),
        cloudflared_bin="/opt/homebrew/bin/cloudflared",
    )
    upsert_ssh_block("box1", block, ssh_config_path=link_cfg)

    assert link_cfg.is_symlink()
    assert "abc-123.trycloudflare.com" in real_cfg.read_text(encoding="utf-8")


def test_redact_secrets_strips_lightning_env_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIGHTNING_API_KEY", "lightning-secret-key-123456")
    monkeypatch.setenv("LIGHTNING_AUTH_TOKEN", "lightning-auth-token-123456")
    text = redact_secrets(
        "key=lightning-secret-key-123456 token=lightning-auth-token-123456"
    )
    assert "lightning-secret-key-123456" not in text
    assert "lightning-auth-token-123456" not in text
    assert text.count("[REDACTED]") == 2


def test_lightning_ssh_block_rejects_bad_paths_and_names() -> None:
    from gbox.ssh_config import format_lightning_ssh_block

    with pytest.raises(ValueError):
        format_lightning_ssh_block(
            name="box",
            studio_id="abc123",
            identity_file=Path('/tmp/key"\n  ProxyCommand id'),
        )
    with pytest.raises(ValueError):
        format_lightning_ssh_block(
            name="box\nHost evil",
            studio_id="abc123",
            identity_file=Path("/tmp/key"),
        )
