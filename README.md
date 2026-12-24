# gbox

Spawn and connect to **Google Colab**, **Kaggle**, and **Lightning AI** GPU/TPU/vCPU boxes over **SSH** and **Superlogical Rex** with one command.

## Quick Start

```bash
# Check local setup
gbox doctor

# List canonical GPU/TPU/vCPU types accepted by provider `spawn` commands
gbox kaggle gpus
gbox colab gpus
gbox lightning gpus
gbox lightning gpus --json

# Spawn a Lightning AI vCPU box (default machine is CPU, 4 vCPU)
gbox lightning spawn --vcpu 4

# Spawn a Lightning AI GPU box (SSH + Rex auto-configured)
gbox lightning spawn --gpu H100

# Spawn a Colab T4 GPU box (SSH + Rex auto-configured)
gbox colab spawn --gpu T4

# Spawn a Kaggle T4 GPU box (private kernel + sshd + Rex + cloudflared or Tailscale)
gbox kaggle spawn --gpu T4

# Connect via standard SSH or Rex
ssh <box-name>
rex -S <box-name> ls
gbox box ssh <box-name>
gbox box rex <box-name> ls

# List active boxes (optionally check live Rex reachability)
gbox box ls --check

# Remove a box (stops remote GPU + cleans ~/.ssh/config + removes Rex host)
gbox box rm <box-name>
```

## Lightning AI

Lightning AI uses its standalone `lightning` CLI. Install it and sign in once:

```bash
brew install lightning-ai/tap/lightning
# or on Linux/macOS (minimal Ubuntu/Debian needs xz-utils for the tarball):
# curl -LsSf https://lightning.ai/cli/install.sh | sh
lightning login
# or: export LIGHTNING_API_KEY=lit_sa_...  (service-account key)
```

Set a default teamspace when you are not inside a Studio:

```bash
gbox config set lightning_teamspace owner/teamspace
```

Lightning AI is vCPU-first in gbox. `gbox lightning spawn` defaults to the 4-vCPU `CPU` machine. Pick a vCPU size with `--vcpu 2|4|8|16|32|64|96`, or a GPU with `--gpu H100`, `--gpu L4`, `--gpu H100:4`, and similar. Add `--interruptible` for a spot instance and `--idle-mins N` to set the Studio auto-sleep timeout (`0` disables it). Pass `--hours N` to set Lightning `--max-runtime`; some top-end GCP machines require it.

SSH uses Lightning's native gateway (`ssh.lightning.ai`) and `~/.ssh/lightning_ed25519`. gbox creates and registers that key when needed. Override the default machine with `gbox config set default_lightning_machine CPU_X_8`.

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
| `gbox kaggle spawn [name]` / `gbox colab spawn [name]` / `gbox lightning spawn [name]` | Spawn box with a persistent step-tree log, bootstrap `sshd` + `rex`, update `~/.ssh/config` & `rex hosts` |
| `gbox kaggle gpus [--json]` / `gbox colab gpus [--json]` / `gbox lightning gpus [--json]` | List canonical GPU/TPU/CPU/vCPU types accepted by `spawn` for that provider (live usage: `gbox lightning usage`) |
| `gbox box ls [--check] [--json]` | List managed boxes and optional live reachability |
| `gbox box ssh <name> [-- cmd]` | Open SSH shell or run a command on a box |
| `gbox box rex <name> [args...]` | Run `rex -S <name> ...` |
| `gbox box log <name>` | View Kaggle kernel logs or Colab/Lightning status info |
| `gbox usage` / `gbox kaggle usage` / `gbox colab usage` / `gbox lightning usage` | Show compute usage — studios and credits for Lightning; quotas for Colab/Kaggle (all providers if omitted) |
| `gbox box prune [--yes]` | Remove expired/unreachable boxes (dry-run unless `--yes`) |
| `gbox box rm <name> \| --all [--force]` | Stop and remove remote box, clean up local SSH + Rex entries |
| `gbox config show\|set\|unset` | Manage defaults (`ssh_key`, `tailscale_auth_key`, `rex_channel`, `lightning_teamspace`, etc.) |
| `gbox doctor` | Verify `rex`, `colab`, `kaggle`, `lightning`, `cloudflared`, and SSH keys |
| `gbox update [--check]` | Check for a newer gbox and update in place via uv (`--check` = check only) |

Legacy flat commands (`gbox up`, `gbox ls`, `gbox stop`, `gbox logs`, `gbox ssh`, `gbox rex`, `gbox prune`, `gbox gpus`) still work as hidden aliases.

## Updates

Run `gbox update` anytime to check and install immediately (`gbox update --check` only checks). Otherwise, after significant commands (`spawn`, `box rm`, `box prune --yes`, `config set/unset`) finish, gbox silently checks — at most once a day — whether a newer version exists on `main`. If one does, it updates itself in the background with `uv tool install --force` and shows a small `auto updating gbox…` loader on your terminal; the change takes effect on your next run. Nothing runs after read-only commands. Opt out with `GBOX_DISABLE_UPDATE_CHECK=1`.
