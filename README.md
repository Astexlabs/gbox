# gbox

Spawn and connect to **Google Colab** and **Kaggle** GPU/TPU boxes over **SSH** and **Superlogical Rex** with one command.

## Quick Start

```bash
# Check local setup
gbox doctor

# List canonical GPU/TPU types accepted by `gbox up` (per provider, optionally JSON)
gbox gpus
gbox gpus colab
gbox gpus kaggle --json

# Spawn a Colab T4 GPU box (SSH + Rex auto-configured)
gbox up colab --gpu T4

# Spawn a Kaggle T4 GPU box (private kernel + sshd + Rex + cloudflared or Tailscale)
gbox up kaggle --gpu T4

# Connect via standard SSH or Rex
ssh <box-name>
rex -S <box-name> ls
gbox ssh <box-name>
gbox rex <box-name> ls

# List active boxes (optionally check live Rex reachability)
gbox ls --check

# Cleanly tear down a box (stops remote GPU + cleans ~/.ssh/config + removes Rex host)
gbox stop <box-name>
```

## Optional: Enable Tailscale Mode

By default (`--transport auto`):
- **Colab** uses native `colab ssh --proxy-mode` + Rex over `ssh://<box>`.
- **Kaggle** uses zero-secret `cloudflared` quick tunnel + Rex over `ssh://<box>`.

If you set a reusable/ephemeral Tailscale auth key:
```bash
gbox config set tailscale_auth_key tskey-auth-...
```
Then `gbox` automatically enrolls:
- **Rex's embedded `tsnet` node** (`https://<box>-rex.<your-tailnet>.ts.net`) on both Colab & Kaggle (zero root/TUN needed), with `ssh://<box>` as automatic fallback in `rex hosts`.
- **Userspace Tailscale SSH** on Kaggle (`ssh <box>`).

## Commands

| Command | Description |
| --- | --- |
| `gbox version` | Print gbox version (same as `gbox --version`) |
| `gbox up <colab\|kaggle> [name]` | Spawn box with a persistent step-tree log, bootstrap `sshd` + `rex`, update `~/.ssh/config` & `rex hosts` |
| `gbox gpus [colab\|kaggle] [--json]` | List canonical GPU/TPU/CPU types accepted by `gbox up` per provider (live quota: `gbox usage`) |
| `gbox ls [--check]` | List managed boxes and optional live reachability |
| `gbox ssh <name> [-- cmd]` | Open SSH shell or run a command on a box |
| `gbox rex <name> [args...]` | Run `rex -S <name> ...` |
| `gbox logs <name>` | View Kaggle kernel logs or Colab session status |
| `gbox usage [colab\|kaggle]` | Show current compute quota and usage (both providers if omitted) |
| `gbox prune [--yes]` | Remove expired/unreachable boxes (dry-run unless `--yes`) |
| `gbox stop <name> \| --all` | Stop remote box and clean up local SSH + Rex entries |
| `gbox config show\|set\|unset` | Manage defaults (`ssh_key`, `tailscale_auth_key`, `rex_channel`, etc.) |
| `gbox doctor` | Verify `rex`, `colab`, `kaggle`, `cloudflared`, and SSH keys |
| `gbox update [--check]` | Check for a newer gbox and update in place via uv (`--check` = check only) |

## Updates

Run `gbox update` anytime to check and install immediately (`gbox update --check` only checks). Otherwise, after significant commands (`up`, `stop`, `prune --yes`, `config set/unset`) finish, gbox silently checks — at most once a day — whether a newer version exists on `main`. If one does, it updates itself in the background with `uv tool install --force` and shows a small `auto updating gbox…` loader on your terminal; the change takes effect on your next run. Nothing runs after read-only commands. Opt out with `GBOX_DISABLE_UPDATE_CHECK=1`.
