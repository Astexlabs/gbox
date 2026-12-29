"""Tests for managed ~/.ssh/config block management."""

from pathlib import Path

from gbox.ssh_config import (
    format_cloudflared_ssh_block,
    format_colab_ssh_block,
    format_tailscale_ssh_block,
    remove_ssh_block,
    upsert_ssh_block,
)


def test_upsert_replace_and_remove_preserves_existing_hosts(tmp_path: Path) -> None:
    cfg = tmp_path / "config"
    cfg.write_text("Host github.com\n  User git\n", encoding="utf-8")
    cfg.chmod(0o600)

    block1 = format_colab_ssh_block(
        name="my-colab",
        colab_session="my-colab",
        identity_file=Path("/Users/test/.ssh/id_ed25519"),
        colab_bin="/Users/test/.local/bin/colab",
    )
    upsert_ssh_block("my-colab", block1, ssh_config_path=cfg)

    content = cfg.read_text(encoding="utf-8")
    assert "Host github.com" in content
    assert "# BEGIN gbox:my-colab" in content
    assert (
        "ProxyCommand /Users/test/.local/bin/colab ssh --proxy-mode -s my-colab"
        in content
    )
    assert (cfg.stat().st_mode & 0o777) == 0o600

    # Replace existing block cleanly without duplicating
    block2 = format_cloudflared_ssh_block(
        name="my-colab",
        tunnel_hostname="abc-123.trycloudflare.com",
        identity_file=Path("/Users/test/.ssh/id_ed25519"),
        cloudflared_bin="/opt/homebrew/bin/cloudflared",
    )
    upsert_ssh_block("my-colab", block2, ssh_config_path=cfg)
    content2 = cfg.read_text(encoding="utf-8")
    assert content2.count("# BEGIN gbox:my-colab") == 1
    assert "abc-123.trycloudflare.com" in content2
    assert "Host github.com" in content2

    # Remove block
    assert remove_ssh_block("my-colab", ssh_config_path=cfg) is True
    assert remove_ssh_block("my-colab", ssh_config_path=cfg) is False
    final = cfg.read_text(encoding="utf-8")
    assert "my-colab" not in final
    assert "Host github.com" in final


def test_tailscale_ssh_block_format() -> None:
    block = format_tailscale_ssh_block(
        name="kag-1",
        tailscale_hostname="kag-1.taildc7bbd.ts.net",
        identity_file=Path("/Users/test/.ssh/id_ed25519"),
    )
    assert "Host kag-1" in block
    assert "HostName kag-1.taildc7bbd.ts.net" in block
    assert "ProxyCommand" not in block
    assert "ConnectTimeout 15" in block
    assert "TCPKeepAlive yes" in block


def test_all_ssh_blocks_include_keepalive_and_connect_timeout() -> None:
    from gbox.ssh_config import format_lightning_ssh_block

    blocks = [
        format_colab_ssh_block("b1", "b1", Path("/Users/test/.ssh/id_ed25519"), "/bin/colab"),
        format_cloudflared_ssh_block("b2", "a.trycloudflare.com", Path("/Users/test/.ssh/id_ed25519"), "/bin/cf"),
        format_tailscale_ssh_block("b3", "b3.tail.ts.net", Path("/Users/test/.ssh/id_ed25519")),
        format_lightning_ssh_block("b4", "01kr17az4bhtfcvpq0k1n0y93b", Path("/Users/test/.ssh/lightning_ed25519")),
    ]
    for block in blocks:
        assert "ConnectTimeout 15" in block
        assert "TCPKeepAlive yes" in block
        assert "ServerAliveInterval 30" in block
        assert "ServerAliveCountMax 6" in block
