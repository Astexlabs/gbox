"""Typer CLI entrypoint for gbox."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from gbox import __version__
from gbox.config import (
    CONFIG_FILE,
    VALID_TRANSPORTS,
    BoxRecord,
    GboxConfig,
    generate_box_name,
    load_boxes,
    load_config,
    redact_secrets,
    remove_box,
    save_config,
    upsert_box,
    validate_box_name,
    validate_rex_channel,
)
from gbox.net import probe_ssh
from gbox.providers.colab import (
    VALID_COLAB_GPUS,
    ColabError,
    require_colab_binary,
    spawn_colab,
    stop_colab,
)
from gbox.providers.kaggle import (
    KaggleError,
    detect_kaggle_username,
    fetch_kaggle_logs,
    spawn_kaggle,
    stop_kaggle,
)
from gbox.rex_client import (
    RexError,
    check_hosts,
    detect_tailnet_domain,
    find_rex_binary,
    require_rex_binary,
    rex_version,
    run_rex,
)

app = typer.Typer(
    name="gbox",
    help="Spawn and connect to Google Colab & Kaggle GPU/TPU boxes via SSH and Superlogical Rex.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)
config_app = typer.Typer(help="View and update gbox defaults.", no_args_is_help=True)
app.add_typer(config_app, name="config")

console = Console()
err_console = Console(stderr=True)


def _format_age(iso_ts: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_ts)
        delta = datetime.now(timezone.utc) - dt.astimezone(timezone.utc)
        secs = int(max(0, delta.total_seconds()))
        if secs < 60:
            return f"{secs}s"
        if secs < 3600:
            return f"{secs // 60}m"
        return f"{secs // 3600}h {(secs % 3600) // 60}m"
    except ValueError:
        return "?"


@app.command()
def version() -> None:
    """Print gbox version."""
    console.print(f"gbox {__version__}")


@app.command()
def up(
    provider: Annotated[str, typer.Argument(help="Provider: 'colab' or 'kaggle'")],
    name: Annotated[
        Optional[str],
        typer.Argument(help="Optional box name (auto-generated if omitted)"),
    ] = None,
    gpu: Annotated[
        Optional[str],
        typer.Option(
            "--gpu",
            "-g",
            help="GPU type (Colab: T4/L4/A100/H100; Kaggle: T4/P100; or CPU)",
        ),
    ] = None,
    tpu: Annotated[
        Optional[str],
        typer.Option("--tpu", help="TPU type (Colab: v5e1/v6e1; Kaggle: v5e8)"),
    ] = None,
    high_mem: Annotated[
        bool, typer.Option("--high-mem", help="Request high-RAM shape (Colab only)")
    ] = False,
    transport: Annotated[
        Optional[str],
        typer.Option(
            "--transport", "-t", help="Transport: auto, tailscale, cloudflared, colab"
        ),
    ] = None,
    no_rex: Annotated[
        bool,
        typer.Option(
            "--no-rex", help="Skip installing/registering Superlogical Rex server"
        ),
    ] = False,
    open_rex: Annotated[
        bool,
        typer.Option(
            "--open",
            help="Create a 'work' Rex session on the new box and bring Rex.app to front",
        ),
    ] = False,
    hours: Annotated[
        Optional[float],
        typer.Option("--hours", help="Max keepalive duration in hours (Kaggle only, default: 8.0)"),
    ] = None,
    idle_mins: Annotated[
        Optional[int],
        typer.Option(
            "--idle-mins",
            help="Auto-shutdown Kaggle box after N idle minutes (0 to disable, default: 30)",
        ),
    ] = None,
    timeout: Annotated[
        Optional[int],
        typer.Option("--timeout", help="Boot wait timeout in seconds (Kaggle only, default: 300)"),
    ] = None,
) -> None:
    """Spawn a new Colab or Kaggle box, configure SSH, and register it in Rex."""
    prov = provider.strip().lower()
    if prov not in {"colab", "kaggle"}:
        err_console.print(f"[red]Unknown provider '{provider}'. Use 'colab' or 'kaggle'.[/red]")
        raise typer.Exit(1)

    if gpu and tpu:
        err_console.print("[red]Specify either --gpu or --tpu, not both.[/red]")
        raise typer.Exit(1)

    if prov == "colab" and (hours is not None or idle_mins is not None or timeout is not None):
        err_console.print("[yellow]Note: --hours, --idle-mins, and --timeout apply to Kaggle only.[/yellow]")

    cfg = load_config()
    eff_transport = (transport or cfg.default_transport or "auto").strip().lower()
    if eff_transport not in VALID_TRANSPORTS:
        err_console.print(
            f"[red]Invalid transport '{eff_transport}'. Choose from: {', '.join(sorted(VALID_TRANSPORTS))}.[/red]"
        )
        raise typer.Exit(1)

    if prov == "kaggle" and eff_transport == "tailscale":
        err_console.print(
            "[yellow]Warning: Kaggle stores private kernel source on Kaggle's servers. "
            "Use a single-use ephemeral Tailscale key, or omit --transport to use zero-secret cloudflared.[/yellow]"
        )

    if not gpu and not tpu:
        gpu = cfg.default_colab_gpu if prov == "colab" else cfg.default_kaggle_gpu

    try:
        acc_for_name = tpu or gpu or "cpu"
        box_name = validate_box_name(name) if name else generate_box_name(prov, acc_for_name)

        existing = load_boxes()
        if box_name in existing:
            err_console.print(
                f"[red]Box '{box_name}' already exists in gbox state. "
                f"Stop it first with `gbox stop {box_name}` or pick another name.[/red]"
            )
            raise typer.Exit(1)

        with console.status(f"[bold cyan]Spawning {prov} box '{box_name}'...[/bold cyan]") as spinner:
            def _update(msg: str) -> None:
                spinner.update(f"[bold cyan]{msg}[/bold cyan]")

            if prov == "colab":
                record = spawn_colab(
                    name=box_name,
                    cfg=cfg,
                    gpu=gpu,
                    tpu=tpu,
                    high_mem=high_mem,
                    transport=eff_transport,
                    install_rex=not no_rex,
                    on_status=_update,
                )
            else:
                eff_idle = cfg.default_kaggle_idle_mins if idle_mins is None else idle_mins
                eff_hours = 8.0 if hours is None else hours
                eff_timeout = 300 if timeout is None else timeout
                record = spawn_kaggle(
                    name=box_name,
                    cfg=cfg,
                    gpu=gpu,
                    tpu=tpu,
                    transport=eff_transport,
                    install_rex=not no_rex,
                    max_hours=eff_hours,
                    idle_mins=eff_idle,
                    boot_timeout=eff_timeout,
                    on_status=_update,
                )
    except (
        ColabError,
        KaggleError,
        RexError,
        FileNotFoundError,
        ValueError,
        subprocess.SubprocessError,
        OSError,
    ) as exc:
        err_console.print(f"[bold red]Error:[/bold red] {redact_secrets(str(exc))}")
        raise typer.Exit(1)

    upsert_box(record)

    if open_rex and record.rex_enabled and find_rex_binary():
        try:
            run_rex(["-S", record.name, "new", "work"], check=False, timeout=15.0)
            if shutil.which("open"):
                subprocess.run(["open", "-a", "Rex"], check=False, timeout=5.0)
        except RexError:
            pass

    lines = [
        f"[bold green]Box ready:[/bold green] [bold]{record.name}[/bold] ({record.provider} · {record.accelerator} · {record.transport})",
        "",
        f"  [cyan]SSH:[/cyan]        ssh {record.ssh_host}",
        f"  [cyan]gbox SSH:[/cyan]   gbox ssh {record.name}",
    ]
    if record.rex_enabled:
        endpoints_str = (
            ", ".join(record.rex_endpoints)
            if record.rex_endpoints
            else f"ssh://{record.ssh_host}"
        )
        lines.append(
            f"  [cyan]Rex CLI:[/cyan]    rex -S {record.name} ls   (or `gbox rex {record.name} ls`)"
        )
        lines.append(
            f"  [cyan]Rex App:[/cyan]    Registered host [bold]{record.name}[/bold] → {endpoints_str}"
        )
    if record.provider == "kaggle" and record.idle_mins > 0:
        lines.append(
            f"  [cyan]Auto-idle:[/cyan]  Shuts down after {record.idle_mins}m with no SSH/Rex/GPU activity"
        )
    lines.append(f"  [cyan]Teardown:[/cyan]   gbox stop {record.name}")

    console.print(Panel("\n".join(lines), title="gbox up", border_style="green"))


@app.command("ls")
def list_boxes(
    check: Annotated[
        bool, typer.Option("--check", "-c", help="Check live Rex host reachability")
    ] = False,
    json_out: Annotated[
        bool, typer.Option("--json", help="Output managed boxes as JSON")
    ] = False,
) -> None:
    """List all gbox-managed Colab and Kaggle boxes."""
    boxes = load_boxes()
    if json_out:
        console.print(json.dumps([rec.to_dict() for rec in boxes.values()], indent=2))
        return

    if not boxes:
        console.print("[dim]No managed boxes. Spawn one with `gbox up colab` or `gbox up kaggle`.[/dim]")
        return

    health: dict[str, str] = {}
    if check:
        with console.status("[cyan]Checking Rex host reachability...[/cyan]"):
            raw = check_hosts(list(boxes.keys()))
            hosts_list = (
                raw.get("hosts", [])
                if isinstance(raw, dict)
                else (raw if isinstance(raw, list) else [])
            )
            for item in hosts_list:
                if isinstance(item, dict) and item.get("label"):
                    health[str(item["label"])] = str(item.get("status", "?"))

    table = Table(title="Managed Boxes")
    table.add_column("Name", style="bold cyan", no_wrap=True)
    table.add_column("Provider", no_wrap=True)
    table.add_column("Accelerator", style="magenta", no_wrap=True)
    table.add_column("Transport", no_wrap=True)
    table.add_column("SSH", no_wrap=True)
    table.add_column("Rex Endpoints", overflow="fold")
    table.add_column("Age", justify="right", no_wrap=True)
    if check:
        table.add_column("Status", no_wrap=True)

    for rec in boxes.values():
        row = [
            rec.name,
            rec.provider,
            rec.accelerator,
            rec.transport,
            f"ssh {rec.ssh_host}",
            ", ".join(rec.rex_endpoints) if rec.rex_enabled else "[dim]disabled[/dim]",
            _format_age(rec.created_at),
        ]
        if check:
            st = health.get(rec.name, "-")
            color = (
                "green"
                if st.lower() in {"reachable", "ok", "online"}
                else ("yellow" if st == "-" else "red")
            )
            row.append(f"[{color}]{st}[/{color}]")
        table.add_row(*row)

    console.print(table)


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def ssh(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Box name")],
) -> None:
    """Open an interactive SSH session (or run a remote command) on a box."""
    if name.startswith("-"):
        err_console.print(f"[red]Invalid box name '{name}'.[/red]")
        raise typer.Exit(1)
    boxes = load_boxes()
    rec = boxes.get(name)
    if not rec:
        err_console.print(f"[yellow]Note: '{name}' is not in gbox state; connecting via ssh directly.[/yellow]")
    host = rec.ssh_host if rec else name
    cmd = ["ssh", "--", host, *ctx.args]
    os.execvp("ssh", cmd)


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def rex(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Box name (Rex host label)")],
) -> None:
    """Run a Superlogical Rex CLI command against a box (defaults to `ls`)."""
    if name.startswith("-"):
        err_console.print(f"[red]Invalid box name '{name}'.[/red]")
        raise typer.Exit(1)
    try:
        rex_bin = require_rex_binary()
    except RexError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)

    extra = ctx.args if ctx.args else ["ls"]
    os.execv(rex_bin, [rex_bin, "-S", name, *extra])


def _stop_one(rec: BoxRecord) -> tuple[BoxRecord, bool, str]:
    if rec.provider == "colab":
        ok, detail = stop_colab(rec)
    elif rec.provider == "kaggle":
        ok, detail = stop_kaggle(rec)
    else:
        ok, detail = True, ""
    return rec, ok, detail


@app.command()
def stop(
    name: Annotated[Optional[str], typer.Argument(help="Box name to stop")] = None,
    all_boxes: Annotated[bool, typer.Option("--all", "-a", help="Stop all managed boxes")] = False,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Remove local state even if remote stop reports an error"),
    ] = False,
) -> None:
    """Stop a box and clean up its SSH config and Rex host registration."""
    boxes = load_boxes()
    if all_boxes:
        targets = list(boxes.values())
    elif name:
        rec = boxes.get(name)
        if not rec:
            err_console.print(
                f"[red]No managed box named '{name}'. Run `gbox ls` to see active boxes.[/red]"
            )
            raise typer.Exit(1)
        targets = [rec]
    else:
        err_console.print("[red]Provide a box name or pass `--all`.[/red]")
        raise typer.Exit(1)

    if not targets:
        console.print("[dim]No boxes to stop.[/dim]")
        return

    had_error = False
    with console.status(f"[yellow]Stopping {len(targets)} box(es)...[/yellow]"):
        with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
            results = list(pool.map(_stop_one, targets))

    for rec, remote_ok, detail in results:
        if remote_ok or force:
            remove_box(rec.name)
            if remote_ok:
                console.print(f"[green]Stopped and cleaned up '{rec.name}'.[/green]")
            else:
                console.print(
                    f"[yellow]Force-removed '{rec.name}' locally (remote stop warning: {detail}).[/yellow]"
                )
        else:
            had_error = True
            err_console.print(
                f"[red]Remote stop failed for '{rec.name}': {detail}[/red]\n"
                f"  Kept local record so you can retry with `gbox stop {rec.name}` or `gbox stop --force {rec.name}`."
            )

    if had_error:
        raise typer.Exit(1)


@app.command()
def prune(
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Actually remove unreachable boxes (default is dry-run)"),
    ] = False,
) -> None:
    """Check managed boxes and remove expired/unreachable ones (dry-run unless `--yes`)."""
    boxes = load_boxes()
    if not boxes:
        console.print("[dim]No managed boxes to prune.[/dim]")
        return

    records = list(boxes.values())

    def _check_one(rec: BoxRecord) -> tuple[BoxRecord, bool, str]:
        ok, err = probe_ssh(rec.ssh_host, retries=2, delay=1.5, overall_timeout=15.0)
        return rec, ok, err

    with console.status(f"[cyan]Checking {len(records)} box(es) in parallel...[/cyan]"):
        with ThreadPoolExecutor(max_workers=min(6, len(records))) as pool:
            checks = list(pool.map(_check_one, records))

    stale: list[BoxRecord] = []
    for rec, ok, _err in checks:
        if ok:
            console.print(f"[green]Reachable:[/green]   {rec.name} ({rec.provider})")
        else:
            console.print(f"[yellow]Unreachable:[/yellow] {rec.name} ({rec.provider})")
            stale.append(rec)

    if not stale:
        console.print("[green]All managed boxes are reachable.[/green]")
        return

    if not yes:
        console.print(
            f"\n[dim]Dry run: {len(stale)} unreachable box(es) found. "
            "Re-run with `gbox prune --yes` to clean them up.[/dim]"
        )
        return

    with console.status(f"[yellow]Pruning {len(stale)} unreachable box(es)...[/yellow]"):
        with ThreadPoolExecutor(max_workers=min(6, len(stale))) as pool:
            results = list(pool.map(_stop_one, stale))

    for rec, _ok, _detail in results:
        remove_box(rec.name)
        console.print(f"[yellow]Pruned '{rec.name}'.[/yellow]")


@app.command()
def logs(
    name: Annotated[str, typer.Argument(help="Box name")],
) -> None:
    """Print execution logs for a Kaggle box (or session info for Colab)."""
    boxes = load_boxes()
    rec = boxes.get(name)
    if not rec:
        err_console.print(f"[red]No managed box named '{name}'.[/red]")
        raise typer.Exit(1)

    if rec.provider == "kaggle":
        try:
            output = fetch_kaggle_logs(rec)
            console.print(output or "[dim](no logs yet)[/dim]")
        except (KaggleError, subprocess.SubprocessError, OSError) as exc:
            err_console.print(f"[red]{redact_secrets(str(exc))}[/red]")
            raise typer.Exit(1)
    else:
        try:
            colab_bin = require_colab_binary()
            proc = subprocess.run(
                [colab_bin, "status", "-s", rec.colab_session or rec.name],
                text=True,
                timeout=30.0,
            )
            raise typer.Exit(proc.returncode)
        except (ColabError, subprocess.SubprocessError, OSError) as exc:
            err_console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)


@config_app.command("show")
def config_show() -> None:
    """Display current gbox configuration."""
    cfg = load_config()
    table = Table(title=f"gbox config ({CONFIG_FILE})")
    table.add_column("Key", style="bold cyan")
    table.add_column("Value")

    for key in GboxConfig.__dataclass_fields__:
        val = getattr(cfg, key)
        if key == "tailscale_auth_key" and val:
            display = f"tskey-...{val[-4:]}" if len(val) > 8 else "***"
        elif val == "" or val is None:
            display = "[dim](unset)[/dim]"
        else:
            display = str(val)
        table.add_row(key, display)

    console.print(table)


@config_app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help="Config key")],
    value: Annotated[str, typer.Argument(help="Config value")],
) -> None:
    """Set a gbox configuration value."""
    if key not in GboxConfig.__dataclass_fields__:
        valid = ", ".join(GboxConfig.__dataclass_fields__)
        err_console.print(f"[red]Unknown key '{key}'. Valid keys: {valid}[/red]")
        raise typer.Exit(1)

    cfg = load_config()
    current = getattr(cfg, key)
    if isinstance(current, int):
        try:
            typed_val: object = int(value)
        except ValueError:
            err_console.print(f"[red]Key '{key}' expects an integer, got '{value}'.[/red]")
            raise typer.Exit(1)
        if key == "default_kaggle_idle_mins" and typed_val < 0:  # type: ignore[operator]
            err_console.print("[red]default_kaggle_idle_mins must be >= 0.[/red]")
            raise typer.Exit(1)
    else:
        typed_val = value.strip()
        if key == "default_transport" and typed_val not in VALID_TRANSPORTS:
            err_console.print(
                f"[red]Invalid default_transport '{typed_val}'. Choose from: {', '.join(sorted(VALID_TRANSPORTS))}.[/red]"
            )
            raise typer.Exit(1)
        if key == "default_colab_gpu" and typed_val.upper() not in (VALID_COLAB_GPUS | {"CPU"}):
            err_console.print(
                f"[red]Invalid default_colab_gpu '{typed_val}'. Choose from: CPU, {', '.join(sorted(VALID_COLAB_GPUS))}.[/red]"
            )
            raise typer.Exit(1)
        if key == "rex_channel":
            try:
                typed_val = validate_rex_channel(str(typed_val))
            except ValueError as exc:
                err_console.print(f"[red]{exc}[/red]")
                raise typer.Exit(1)

    setattr(cfg, key, typed_val)
    save_config(cfg)
    shown = "***" if "key" in key and "ssh" not in key else str(typed_val)
    console.print(f"[green]Set {key} = {shown}[/green]")


@config_app.command("unset")
def config_unset(
    key: Annotated[str, typer.Argument(help="Config key to reset")],
) -> None:
    """Reset a gbox configuration value to its default."""
    if key not in GboxConfig.__dataclass_fields__:
        valid = ", ".join(GboxConfig.__dataclass_fields__)
        err_console.print(f"[red]Unknown key '{key}'. Valid keys: {valid}[/red]")
        raise typer.Exit(1)
    cfg = load_config()
    default_val = getattr(GboxConfig(), key)
    setattr(cfg, key, default_val)
    save_config(cfg)
    console.print(f"[green]Reset {key} to default ({default_val!r})[/green]")


def _query_colab_usage() -> tuple[list[tuple[str, str]], str | None]:
    """Query `colab usage` and return ([(metric, value), ...], error)."""
    colab_bin = shutil.which("colab")
    if not colab_bin:
        return [], "colab CLI not found"
    try:
        proc = subprocess.run([colab_bin, "usage"], capture_output=True, text=True, timeout=20.0)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], str(exc)
    if proc.returncode != 0:
        return [], (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()

    rows: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("[colab]"):
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            rows.append((k.strip(), v.strip()))
    return rows, None


def _query_kaggle_quota() -> tuple[list[dict[str, str]], str | None]:
    """Query `kaggle quota` and return ([{resource, used, remaining, total, refreshAt}, ...], error)."""
    kaggle_bin = shutil.which("kaggle")
    if not kaggle_bin:
        return [], "kaggle CLI not found"
    try:
        proc = subprocess.run([kaggle_bin, "quota"], capture_output=True, text=True, timeout=20.0)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], str(exc)
    if proc.returncode != 0:
        return [], (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()

    rows: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] not in {"resource", "--------"} and not parts[0].startswith("-"):
            rows.append(
                {
                    "resource": parts[0],
                    "used": parts[1],
                    "remaining": parts[2],
                    "total": parts[3],
                    "refreshAt": parts[4],
                }
            )
    return rows, None


@app.command()
def usage(
    provider: Annotated[
        Optional[str],
        typer.Argument(help="Optional provider: 'colab' or 'kaggle' (both if omitted)"),
    ] = None,
) -> None:
    """Show current compute quota and usage for Google Colab and Kaggle."""
    prov = provider.strip().lower() if provider else None
    if prov and prov not in {"colab", "kaggle"}:
        err_console.print(f"[red]Unknown provider '{provider}'. Use 'colab' or 'kaggle'.[/red]")
        raise typer.Exit(1)

    want_colab = prov in {None, "colab"}
    want_kaggle = prov in {None, "kaggle"}

    colab_res: tuple[list[tuple[str, str]], str | None] = ([], None)
    kaggle_res: tuple[list[dict[str, str]], str | None] = ([], None)

    with console.status("[cyan]Querying usage & quotas...[/cyan]"):
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_colab = pool.submit(_query_colab_usage) if want_colab else None
            f_kaggle = pool.submit(_query_kaggle_quota) if want_kaggle else None
            if f_colab:
                colab_res = f_colab.result()
            if f_kaggle:
                kaggle_res = f_kaggle.result()

    if want_colab:
        rows, err = colab_res
        ctable = Table(title="Google Colab Usage")
        ctable.add_column("Metric", style="bold cyan")
        ctable.add_column("Value")
        if err:
            ctable.add_row("Error", f"[red]{err}[/red]")
        elif rows:
            for k, v in rows:
                ctable.add_row(k, v)
        else:
            ctable.add_row("Status", "[dim]No usage data returned[/dim]")
        console.print(ctable)

    if want_kaggle:
        krows, kerr = kaggle_res
        ktable = Table(title="Kaggle Weekly Quota")
        ktable.add_column("Resource", style="bold magenta")
        ktable.add_column("Used", justify="right")
        ktable.add_column("Remaining", justify="right", style="green")
        ktable.add_column("Total", justify="right")
        ktable.add_column("Refreshes")
        if kerr:
            ktable.add_row("Error", "-", "-", "-", f"[red]{kerr}[/red]")
        elif krows:
            for r in krows:
                ktable.add_row(
                    r["resource"],
                    r["used"],
                    r["remaining"],
                    r["total"],
                    r["refreshAt"],
                )
        else:
            ktable.add_row("-", "-", "-", "-", "[dim]No quota data returned[/dim]")
        console.print(ktable)


@app.command()
def doctor() -> None:
    """Check local prerequisites (rex, colab, kaggle, cloudflared, SSH keys, Tailscale)."""
    cfg = load_config()
    table = Table(title="gbox doctor")
    table.add_column("Component", style="bold")
    table.add_column("Status")
    table.add_column("Details")

    rex_bin = find_rex_binary()
    if rex_bin:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ver = pool.submit(rex_version)
            f_ts = pool.submit(detect_tailnet_domain)
            ver = f_ver.result() or "installed"
            ts_dom = f_ts.result()
        extra = f" · tailnet: {ts_dom}" if ts_dom else ""
        table.add_row("Rex CLI", "[green]OK[/green]", f"{ver} ({rex_bin}){extra}")
    else:
        table.add_row("Rex CLI", "[red]MISSING[/red]", "Install Rex.app or symlink `rex` to ~/.local/bin")

    colab_bin = shutil.which("colab")
    table.add_row(
        "Colab CLI",
        "[green]OK[/green]" if colab_bin else "[red]MISSING[/red]",
        colab_bin or "uv tool install google-colab-cli",
    )

    kaggle_bin = shutil.which("kaggle")
    if kaggle_bin:
        try:
            k_user = detect_kaggle_username()
            table.add_row("Kaggle CLI", "[green]OK[/green]", f"{kaggle_bin} (user: {k_user})")
        except KaggleError as exc:
            table.add_row("Kaggle CLI", "[yellow]WARN[/yellow]", str(exc))
    else:
        table.add_row("Kaggle CLI", "[red]MISSING[/red]", "uv tool install kaggle")

    cf_bin = shutil.which("cloudflared")
    table.add_row(
        "cloudflared",
        "[green]OK[/green]" if cf_bin else "[yellow]OPTIONAL[/yellow]",
        cf_bin or "brew install cloudflared (needed for zero-secret Kaggle SSH)",
    )

    try:
        pub = cfg.resolved_ssh_pubkey()
        table.add_row("SSH Key", "[green]OK[/green]", str(pub))
    except FileNotFoundError as exc:
        table.add_row("SSH Key", "[red]MISSING[/red]", str(exc))

    ts_key = cfg.effective_tailscale_auth_key()
    table.add_row(
        "Tailscale Auth Key",
        "[green]CONFIGURED[/green]" if ts_key else "[dim]NOT SET[/dim]",
        "Used for Colab Tailscale (Kaggle defaults to zero-secret cloudflared)"
        if ts_key
        else "Optional — fallback: Colab ProxyCommand & Kaggle cloudflared",
    )

    console.print(table)


if __name__ == "__main__":
    app()
