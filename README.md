# gbox

Get a cloud GPU box you can SSH into, with one command. Works with Google Colab, Kaggle and Lightning AI.

```bash
curl -fsSL https://gbox.astexlabs.com/install.sh | sh
gbox doctor                     # check your setup

gbox colab spawn --gpu T4       # or: kaggle, lightning
ssh <box-name>
gbox box rm <box-name>          # stop it and clean up
```

gbox starts the machine, sets up SSH and Superlogical Rex, and writes your `~/.ssh/config`, so editors and coding agents can use the box like any other host.

## Providers

| Provider | Machines | Disk |
| --- | --- | --- |
| Colab | GPU, TPU | Temporary |
| Kaggle | GPU, TPU | Temporary |
| Lightning AI | vCPU, GPU | Persistent: sleep, wake, clone, resize |

`gbox <provider> gpus` lists the exact types. You sign in with each provider's own CLI, and their quotas and prices apply.

## Everyday commands

| Command | What it does |
| --- | --- |
| `gbox box ls --check` | List boxes and whether they respond |
| `gbox usage` | Show quota and credits |
| `gbox box sleep <name>` | Pause a Lightning box and keep its disk |
| `gbox box prune` | Preview dead boxes to remove (`--yes` removes them) |
| `gbox exit up <name>` | Route your traffic through a box with Tailscale |

gbox updates itself in the background, at most once a day. Set `GBOX_DISABLE_UPDATE_CHECK=1` to turn that off.

[Full reference](docs/reference.md): Lightning setup, Tailscale, every command.

## Development

```bash
uv run --extra dev pytest -q
```

## License

MIT. The website also uses components from [React Bits](https://github.com/DavidHDev/react-bits) (`BorderGlow`, `DotGrid`, `FuzzyText`, `Heatwave` and `LaserFlow` in `web/app`), which keep [their own license](web/app/REACT-BITS-LICENSE.md).
