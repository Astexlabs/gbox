"""Typer CLI entrypoint for gbox."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from sys import float_info
from typing import Annotated, Callable, Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from gbox import __version__, updater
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
    short_name,
    upsert_box,
    validate_box_name,
    validate_lightning_teamspace,
    validate_rex_channel,
    validate_ssh_key_setting,
)
from gbox.net import probe_ssh
from gbox.providers.colab import (
    COLAB_GPUS,
    COLAB_TPUS,
    VALID_COLAB_GPUS,
    ColabError,
    require_colab_binary,
    resolve_colab_accelerator,
    spawn_colab,
    stop_colab,
)
from gbox.providers.kaggle import (
    KAGGLE_ACCELERATORS,
    KAGGLE_GPUS,
    KAGGLE_TPUS,
    VALID_KAGGLE_GPUS,
    KaggleError,
    detect_kaggle_username,
    fetch_kaggle_logs,
    resolve_kaggle_accelerator,
    spawn_kaggle,
    stop_kaggle,
)
from gbox.providers.lightning import (
    LIGHTNING_GPU_MACHINES,
    LIGHTNING_VCPU_ALIAS_MACHINES,
    LIGHTNING_VCPU_COUNTS,
    LIGHTNING_VCPU_OPTIONS,
    cleanup_lightning_local,
    effective_lightning_teamspace,
    LightningError,
    fetch_lightning_logs,
    lightning_auth_status,
    lightning_ssh_key_ready,
    lightning_version,
    query_lightning_usage,
    resolve_lightning_machine,
    spawn_lightning,
    stop_lightning,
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
from gbox.ssh_config import validate_hostname

MAX_IDLE_MINS = 1440

app = typer.Typer(
    name="gbox",
    help="Spawn and connect to Google Colab, Kaggle, and Lightning AI boxes via SSH and Superlogical Rex.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    rich_markup_mode="rich",
)
config_app = typer.Typer(help="View and update gbox defaults.", no_args_is_help=True)
app.add_typer(config_app, name="config")
box_app = typer.Typer(help="Manage spawned boxes.", no_args_is_help=True)
app.add_typer(box_app, name="box")
kaggle_app = typer.Typer(help="Kaggle provider commands.", no_args_is_help=True)
app.add_typer(kaggle_app, name="kaggle")
colab_app = typer.Typer(help="Colab provider commands.", no_args_is_help=True)
app.add_typer(colab_app, name="colab")
lightning_app = typer.Typer(help="Lightning AI provider commands.", no_args_is_help=True)
app.add_typer(lightning_app, name="lightning")

console = Console()
err_console = Console(stderr=True)
_ANSI_CTRL_RE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[@-Z\\-_]"
    r"|[\x00-\x1f\x7f-\x9f]"
)
_ANSI_MULTILINE_RE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[@-Z\\-_]"
    r"|[\x00-\x09\x0b-\x1f\x7f-\x9f]"
)
_KAGGLE_POLL_RE = re.compile(r"^Kaggle status \(([^)]*)\): (.*)$")


def _safe_cell(value: object) -> str:
    """Strip terminal escape/control sequences and escape Rich markup for table cells."""
    cleaned = _ANSI_CTRL_RE.sub("", str(value))
    return escape(cleaned)


def _format_age(iso_ts: object) -> str:
    if not isinstance(iso_ts, str):
        return "?"
    try:
        dt = datetime.fromisoformat(iso_ts)
        delta = datetime.now(timezone.utc) - dt.astimezone(timezone.utc)
        secs = int(max(0, delta.total_seconds()))
        if secs < 60:
            return f"{secs}s"
        if secs < 3600:
            return f"{secs // 60}m"
        return f"{secs // 3600}h {(secs % 3600) // 60}m"
    except (ValueError, OverflowError, OSError):
        return "?"


def _elapsed_label(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m {total % 60:02d}s"


def _compact_waited(text: str) -> str:
    match = re.fullmatch(r"(\d+)m(\d\d)s(?:/(\d+)m(\d\d)s)?", text.replace(" ", ""))
    if not match:
        return text.replace(" ", "")
    waited_min, waited_sec = int(match.group(1)), int(match.group(2))
    waited = f"{waited_min}m{waited_sec}s" if waited_min else f"{waited_sec}s"
    if match.group(3) is None:
        return waited
    total_min, total_sec = int(match.group(3)), int(match.group(4))
    if total_min and total_sec:
        total = f"{total_min}m{total_sec}s"
    elif total_min:
        total = f"{total_min}m"
    else:
        total = f"{total_sec}s"
    return f"{waited}/{total}"


class _AcquisitionLog:
    """Append-only step tree for box acquisition; lines are never overwritten."""

    def __init__(self, title: str) -> None:
        self._start = time.monotonic()
        self._phases: set[str] = set()
        self._last_detail: str | None = None
        self._last_detail_at = self._start
        self._finished = False
        self._print(f"[bold cyan]{escape(title)}...[/bold cyan]")

    def _print(self, line: str) -> None:
        try:
            console.print(line)
        except OSError:
            pass

    def update(self, message: str) -> None:
        msg = message.strip()
        if not msg or self._finished:
            return
        now = time.monotonic()
        poll = _KAGGLE_POLL_RE.match(msg)
        if poll:
            detail = poll.group(2).strip()
            if detail == self._last_detail and now - self._last_detail_at < 30.0:
                return
            self._last_detail = detail
            self._last_detail_at = now
            self._print(
                f"│   └─ {_safe_cell(redact_secrets(detail))} [dim](waited {_safe_cell(_compact_waited(poll.group(1)))})[/dim]"
            )
            return
        if msg in self._phases:
            return
        self._phases.add(msg)
        self._last_detail = None
        self._print(f"├─ [+{_elapsed_label(now - self._start)}] {_safe_cell(redact_secrets(msg))}")

    def finish(self, ok: bool) -> None:
        if self._finished:
            return
        self._finished = True
        label = _elapsed_label(time.monotonic() - self._start)
        if ok:
            self._print(f"└─ [+{label}] Done in {label}")
        else:
            self._print(f"└─ [+{label}] Failed after {label}")


def _maybe_autoupdate() -> None:
    try:
        if not updater.should_check():
            return
        subprocess.Popen(
            [sys.executable, "-E", "-P", "-m", "gbox.cli", "_autoupdate"],
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, ValueError):
        pass


def _start_update_loader(latest: str) -> Callable[[bool, str | None], None]:
    try:
        tty = open("/dev/tty", "w", encoding="utf-8")
    except OSError:
        return lambda _ok, _ver: None
    safe_latest = redact_secrets(_ANSI_CTRL_RE.sub("", str(latest)))
    safe_repo = redact_secrets(_ANSI_CTRL_RE.sub("", str(updater.UPDATE_REPO_URL)))
    stop = threading.Event()
    frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def spin() -> None:
        index = 0
        while not stop.is_set():
            try:
                tty.write(f"\r\x1b[2K{frames[index % len(frames)]} auto updating gbox to {safe_latest}…")
                tty.flush()
            except OSError:
                return
            index += 1
            stop.wait(0.12)

    thread = threading.Thread(target=spin, daemon=True)
    thread.start()

    def finish(ok: bool, _ver: str | None) -> None:
        stop.set()
        thread.join(timeout=2)
        try:
            if ok:
                tty.write(f"\r\x1b[2K✓ gbox updated to {safe_latest} — takes effect on next run\n")
            else:
                tty.write(
                    f"\r\x1b[2K✗ auto-update failed — update manually with: uv tool install --force {safe_repo}\n"
                )
            tty.flush()
            tty.close()
        except OSError:
            pass

    return finish


@app.command("_autoupdate", hidden=True)
def _autoupdate() -> None:
    try:
        updater.check_and_update(current_version=__version__, on_update_start=_start_update_loader)
    except Exception:
        pass


def _version_callback(show: bool) -> None:
    if show:
        version()
        raise typer.Exit()


@app.callback()
def main(
    show_version: Annotated[
        bool,
        typer.Option("--version", "-V", callback=_version_callback, is_eager=True, help="Print gbox version"),
    ] = False,
) -> None:
    pass


@app.command()
def version() -> None:
    """Print gbox version."""
    console.print(f"gbox {__version__}")


@app.command()
def update(
    check_only: Annotated[
        bool,
        typer.Option("--check", help="Only check for a newer version; do not install"),
    ] = False,
) -> None:
    """Check for a newer gbox version and update in place (via uv)."""
    try:
        with console.status("[cyan]Checking for updates…[/cyan]"):
            found = updater.fetch_latest_ref()
    except Exception:
        found = None
    if found is None:
        _print_error(
            f"Could not check for updates. Check your network, or update manually with: uv tool install --force {updater.UPDATE_REPO_URL}"
        )
        raise typer.Exit(1)
    latest, ref = found
    updater.write_state(time.time(), latest)
    if not updater.is_newer(latest, __version__):
        console.print(f"[green]✓[/green] gbox is up to date ({__version__}).")
        return
    if check_only:
        console.print(
            f"Update available: gbox {__version__} → {escape(latest)}. Run `gbox update` to install."
        )
        return
    install_exc: Exception | None = None
    result = None
    with console.status(f"[cyan]Updating gbox to {escape(latest)}…[/cyan]"):
        try:
            result = updater.default_install(ref=ref)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            install_exc = exc
    if install_exc is not None:
        detail = _ANSI_CTRL_RE.sub("", redact_secrets(str(install_exc)))
        _print_error(
            f"Update failed: {detail}. Update manually with: uv tool install --force {updater.UPDATE_REPO_URL}"
        )
        raise typer.Exit(1)
    assert result is not None
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        detail = tail[-1] if tail else f"exit {result.returncode}"
        detail = _ANSI_CTRL_RE.sub("", redact_secrets(detail))
        _print_error(
            f"Update failed: {detail}. Update manually with: uv tool install --force {updater.UPDATE_REPO_URL}"
        )
        raise typer.Exit(1)
    console.print(f"[green]✓[/green] Updated gbox to {escape(latest)} — takes effect on next run.")


_BoxNameArgument = Annotated[
    Optional[str],
    typer.Argument(help="Optional box name (auto-generated if omitted)"),
]
_GpuOption = Annotated[
    Optional[str],
    typer.Option(
        "--gpu",
        "-g",
        help="GPU type (Colab: T4/L4/G4/A100/H100; Kaggle: T4/T4X2/P100 (retired upstream, substituted); Lightning: CPU or T4/L4/L40S/RTXP_6000/A100/H100/H200/B200 with :N or _X_N)",
    ),
]
_VcpuOption = Annotated[
    Optional[str],
    typer.Option("--vcpu", help="Lightning vCPU count: 2/4/8/16/32/64/96"),
]
_InterruptibleOption = Annotated[
    bool,
    typer.Option("--interruptible", help="Use an interruptible (spot) instance (Lightning only)"),
]
_TpuOption = Annotated[
    Optional[str],
    typer.Option("--tpu", help="TPU type (Colab: v5e1/v6e1; Kaggle: v5e8)"),
]
_HighMemOption = Annotated[
    bool, typer.Option("--high-mem", help="Request high-RAM shape (Colab only)")
]
_TransportOption = Annotated[
    Optional[str],
    typer.Option("--transport", "-t", help="Transport: auto, tailscale, cloudflared, colab, lightning"),
]
_NoRexOption = Annotated[
    bool,
    typer.Option("--no-rex", help="Skip installing/registering Superlogical Rex server"),
]
_OpenRexOption = Annotated[
    bool,
    typer.Option(
        "--open",
        help="Create a 'work' Rex session on the new box and bring Rex.app to front",
    ),
]
_HoursOption = Annotated[
    Optional[float],
    typer.Option(
        "--hours",
        help="Max runtime in hours (Kaggle keepalive default: 8.0; Lightning optional max-runtime)",
    ),
]
_IdleMinsOption = Annotated[
    Optional[int],
    typer.Option(
        "--idle-mins",
        help="Auto-shutdown after N idle minutes (Kaggle default: 30; Lightning optional, 0 disables)",
    ),
]
_TimeoutOption = Annotated[
    Optional[int],
    typer.Option(
        "--timeout",
        help="Boot wait timeout in seconds (Kaggle default: 300; Lightning default: 600)",
    ),
]


def _spawn_box(
    provider: str,
    name: Optional[str],
    gpu: Optional[str],
    tpu: Optional[str],
    high_mem: bool,
    transport: Optional[str],
    no_rex: bool,
    open_rex: bool,
    hours: Optional[float],
    idle_mins: Optional[int],
    timeout: Optional[int],
    vcpu: Optional[str] = None,
    interruptible: bool = False,
) -> None:
    prov = provider.strip().lower()
    if prov not in {"colab", "kaggle", "lightning"}:
        err_console.print(
            f"[red]Unknown provider '{_safe_cell(short_name(redact_secrets(provider)))}'. Use 'colab', 'kaggle', or 'lightning'.[/red]"
        )
        raise typer.Exit(1)

    cfg = load_config()
    if prov == "colab":
        if gpu is None and tpu is None:
            gpu = cfg.default_colab_gpu
    elif prov == "kaggle":
        if gpu is None and tpu is None:
            gpu = cfg.default_kaggle_gpu
    elif gpu is None and vcpu is None:
        gpu = cfg.default_lightning_machine

    acq: _AcquisitionLog | None = None
    try:
        if prov == "colab" and (hours is not None or idle_mins is not None or timeout is not None):
            err_console.print(
                "[yellow]Note: --hours, --idle-mins, and --timeout apply to Kaggle and Lightning only.[/yellow]"
            )
        if prov in {"kaggle", "lightning"} and high_mem:
            err_console.print("[yellow]Note: --high-mem applies to Colab only.[/yellow]")
        if prov != "lightning" and (vcpu is not None or interruptible):
            err_console.print("[yellow]Note: --vcpu and --interruptible apply to Lightning only.[/yellow]")

        if prov == "colab":
            transports = VALID_TRANSPORTS - {"lightning"}
        elif prov == "kaggle":
            transports = VALID_TRANSPORTS - {"colab", "lightning"}
        else:
            transports = {"auto", "lightning"}
        if transport is None:
            configured_transport = (cfg.default_transport or "auto").strip().lower()
            eff_transport = configured_transport if configured_transport in transports else "auto"
        else:
            eff_transport = transport.strip().lower()
        if eff_transport not in transports:
            raise ValueError(f"Invalid --transport for {prov}. Choose from: {', '.join(sorted(transports))}.")

        if prov == "kaggle":
            eff_idle: int | None = cfg.default_kaggle_idle_mins if idle_mins is None else idle_mins
            eff_hours: float | None = 8.0 if hours is None else hours
            eff_timeout = 300 if timeout is None else timeout
        elif prov == "lightning":
            eff_idle = idle_mins
            eff_hours = hours
            eff_timeout = 600 if timeout is None else timeout
        else:
            eff_idle = cfg.default_kaggle_idle_mins if idle_mins is None else idle_mins
            eff_hours = 8.0 if hours is None else hours
            eff_timeout = 300 if timeout is None else timeout
        if eff_hours is not None and (not math.isfinite(eff_hours * 3600) or eff_hours <= 0):
            raise ValueError("--hours must be > 0 and representable in seconds.")
        if prov == "lightning" and eff_hours is not None and eff_hours * 3600 < 1:
            raise ValueError("--hours must be at least 1 second (>= 0.00028 hours).")
        if (idle_mins is not None or prov == "kaggle") and not 0 <= eff_idle <= MAX_IDLE_MINS:
            raise ValueError(f"--idle-mins must be between 0 and {MAX_IDLE_MINS}.")
        if not 0 < eff_timeout <= float_info.max:
            raise ValueError("--timeout must be > 0 and representable in seconds.")

        machine = ""
        if prov == "colab":
            resolve_colab_accelerator(gpu, tpu)
        elif prov == "kaggle":
            resolve_kaggle_accelerator(gpu, tpu)
        else:
            if tpu is not None:
                raise ValueError("--tpu is not supported for Lightning. Use --vcpu or --gpu.")
            machine = resolve_lightning_machine(gpu, vcpu)

        acc_for_name = machine if prov == "lightning" else (tpu or gpu or "cpu")
        box_name = validate_box_name(name) if name is not None else generate_box_name(prov, acc_for_name)

        if prov == "kaggle" and eff_transport == "tailscale":
            err_console.print(
                "[yellow]Warning: Kaggle stores private kernel source on Kaggle's servers. "
                "Use a single-use ephemeral Tailscale key, or omit --transport to use zero-secret cloudflared.[/yellow]"
            )

        existing = load_boxes()
        if box_name in existing:
            err_console.print(
                f"[red]Box '{box_name}' already exists in gbox state. "
                f"Remove it first with `gbox box rm {box_name}` or pick another name.[/red]"
            )
            raise typer.Exit(1)

        acq = _AcquisitionLog(f"Spawning {prov} box '{box_name}'")
        if prov == "colab":
            record = spawn_colab(
                name=box_name,
                cfg=cfg,
                gpu=gpu,
                tpu=tpu,
                high_mem=high_mem,
                transport=eff_transport,
                install_rex=not no_rex,
                on_status=acq.update,
            )
        elif prov == "kaggle":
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
                on_status=acq.update,
            )
        else:
            record = spawn_lightning(
                name=box_name,
                cfg=cfg,
                gpu=gpu,
                vcpu=vcpu,
                interruptible=interruptible,
                transport=eff_transport,
                install_rex=not no_rex,
                idle_mins=eff_idle,
                max_hours=eff_hours,
                boot_timeout=eff_timeout,
                on_status=acq.update,
            )
    except (
        ColabError,
        KaggleError,
        LightningError,
        RexError,
        ValueError,
        subprocess.SubprocessError,
        OSError,
    ) as exc:
        if acq is not None:
            acq.finish(ok=False)
        _print_error(exc)
        raise typer.Exit(1)
    except BaseException:
        if acq is not None:
            acq.finish(ok=False)
        raise

    try:
        upsert_box(record)
        if acq is not None:
            acq.finish(ok=True)
    except OSError as exc:
        if acq is not None:
            acq.finish(ok=False)
        _print_error(f"Could not save box state: {exc}")
        try:
            _, stopped, detail = _stop_one(record)
        except (
            ColabError,
            KaggleError,
            LightningError,
            RexError,
            OSError,
            subprocess.SubprocessError,
        ) as cleanup_exc:
            stopped, detail = False, str(cleanup_exc)
        if not stopped:
            _print_error(f"Could not roll back box {short_name(record.name)!r}: {detail}")
        raise typer.Exit(1)

    if open_rex and record.rex_enabled:
        try:
            if find_rex_binary():
                run_rex(["-S", record.name, "new", "work"], check=False, timeout=15.0)
                if shutil.which("open"):
                    subprocess.run(["open", "-a", "Rex"], check=False, timeout=5.0)
        except (RexError, subprocess.SubprocessError, OSError) as exc:
            err_console.print(f"[yellow]Warning:[/yellow] Could not open Rex: {escape(redact_secrets(str(exc)))}")

    lines = [
        f"[bold green]Box ready:[/bold green] [bold]{record.name}[/bold] ({record.provider} · {record.accelerator} · {record.transport})",
        "",
        f"  [cyan]SSH:[/cyan]        ssh {record.ssh_host}",
        f"  [cyan]gbox SSH:[/cyan]   gbox box ssh {record.name}",
    ]
    if record.rex_enabled:
        endpoints_str = (
            ", ".join(record.rex_endpoints)
            if record.rex_endpoints
            else f"ssh://{record.ssh_host}"
        )
        lines.append(
            f"  [cyan]Rex CLI:[/cyan]    rex -S {record.name} ls   (or `gbox box rex {record.name} ls`)"
        )
        lines.append(
            f"  [cyan]Rex App:[/cyan]    Registered host [bold]{record.name}[/bold] → {endpoints_str}"
        )
    if record.provider == "kaggle" and record.idle_mins > 0:
        lines.append(
            f"  [cyan]Auto-idle:[/cyan]  Shuts down after {record.idle_mins}m with no SSH/Rex/GPU activity"
        )
    elif record.provider == "lightning" and record.idle_mins > 0:
        lines.append(
            f"  [cyan]Auto-sleep:[/cyan] Stops after {record.idle_mins}m idle via Lightning auto-sleep"
        )
    lines.append(f"  [cyan]Teardown:[/cyan]   gbox box rm {record.name}")

    console.print(Panel("\n".join(lines), title=f"gbox {prov} spawn", border_style="green"))
    _maybe_autoupdate()


@app.command("up", hidden=True)
def _legacy_up(
    provider: Annotated[str, typer.Argument(help="Provider: 'colab', 'kaggle', or 'lightning'")],
    name: _BoxNameArgument = None,
    gpu: _GpuOption = None,
    vcpu: _VcpuOption = None,
    interruptible: _InterruptibleOption = False,
    tpu: _TpuOption = None,
    high_mem: _HighMemOption = False,
    transport: _TransportOption = None,
    no_rex: _NoRexOption = False,
    open_rex: _OpenRexOption = False,
    hours: _HoursOption = None,
    idle_mins: _IdleMinsOption = None,
    timeout: _TimeoutOption = None,
) -> None:
    """Spawn a new Colab, Kaggle, or Lightning box, configure SSH, and register it in Rex."""
    _spawn_box(
        provider, name, gpu, tpu, high_mem, transport, no_rex, open_rex,
        hours, idle_mins, timeout, vcpu, interruptible,
    )


def _make_spawn_command(prov: str):
    def _spawn_cmd(
        name: _BoxNameArgument = None,
        gpu: _GpuOption = None,
        vcpu: _VcpuOption = None,
        interruptible: _InterruptibleOption = False,
        tpu: _TpuOption = None,
        high_mem: _HighMemOption = False,
        transport: _TransportOption = None,
        no_rex: _NoRexOption = False,
        open_rex: _OpenRexOption = False,
        hours: _HoursOption = None,
        idle_mins: _IdleMinsOption = None,
        timeout: _TimeoutOption = None,
    ) -> None:
        _spawn_box(
            prov, name, gpu, tpu, high_mem, transport, no_rex, open_rex,
            hours, idle_mins, timeout, vcpu, interruptible,
        )

    _spawn_cmd.__doc__ = f"Spawn a new {prov} box, configure SSH, and register it in Rex."
    return _spawn_cmd


kaggle_app.command("spawn")(_make_spawn_command("kaggle"))
colab_app.command("spawn")(_make_spawn_command("colab"))
lightning_app.command("spawn")(_make_spawn_command("lightning"))


@app.command("ls", hidden=True)
@box_app.command("ls")
def list_boxes(
    check: Annotated[
        bool, typer.Option("--check", "-c", help="Check live Rex host reachability")
    ] = False,
    json_out: Annotated[
        bool, typer.Option("--json", help="Output managed boxes as JSON")
    ] = False,
) -> None:
    """List all gbox-managed Colab, Kaggle, and Lightning boxes."""
    boxes = load_boxes()
    if json_out:
        typer.echo(json.dumps([rec.to_dict() for rec in boxes.values()], indent=2, allow_nan=False))
        return

    if not boxes:
        console.print("[dim]No managed boxes. Spawn one with `gbox colab spawn`, `gbox kaggle spawn`, or `gbox lightning spawn`.[/dim]")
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
            _safe_cell(rec.name),
            _safe_cell(rec.provider),
            _safe_cell(rec.accelerator),
            _safe_cell(rec.transport),
            f"ssh {_safe_cell(rec.ssh_host)}",
            ", ".join(_safe_cell(ep) for ep in rec.rex_endpoints) if rec.rex_enabled else "[dim]disabled[/dim]",
            _format_age(rec.created_at),
        ]
        if check:
            st = health.get(rec.name, "-")
            color = (
                "green"
                if st.lower() in {"reachable", "ok", "online"}
                else ("yellow" if st == "-" else "red")
            )
            row.append(f"[{color}]{_safe_cell(st)}[/{color}]")
        table.add_row(*row)

    console.print(table)


def _gpu_rows(cfg: GboxConfig, prov: str | None) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    colab_default = cfg.default_colab_gpu.upper()
    kaggle_default = {"NVIDIATESLAT4": "T4", "NVIDIATESLAP100": "P100"}.get(
        cfg.default_kaggle_gpu.upper(), cfg.default_kaggle_gpu.upper()
    )
    try:
        lightning_default: str | None = resolve_lightning_machine(
            cfg.default_lightning_machine, None
        )
    except LightningError:
        lightning_default = None
    if prov in {None, "lightning"}:
        for vcpus, machine in LIGHTNING_VCPU_OPTIONS:
            rows.append(
                {
                    "provider": "lightning",
                    "type": machine,
                    "kind": "vcpu",
                    "flag": "--vcpu",
                    "accelerator": machine,
                    "is_default": lightning_default == machine,
                    "example": f"gbox lightning spawn --vcpu {vcpus}",
                    "note": f"{vcpus} vCPU",
                }
            )
        for alias, canonical in LIGHTNING_VCPU_ALIAS_MACHINES:
            rows.append(
                {
                    "provider": "lightning",
                    "type": alias,
                    "kind": "vcpu",
                    "flag": "--gpu",
                    "accelerator": canonical,
                    "is_default": False,
                    "example": f"gbox lightning spawn --gpu {alias}",
                    "note": f"alias of {canonical}",
                }
            )
        for gpu in LIGHTNING_GPU_MACHINES:
            rows.append(
                {
                    "provider": "lightning",
                    "type": gpu,
                    "kind": "gpu",
                    "flag": "--gpu",
                    "accelerator": gpu,
                    "is_default": lightning_default == gpu,
                    "example": f"gbox lightning spawn --gpu {gpu}",
                    "note": "",
                }
            )
    if prov in {None, "colab"}:
        for gpu in COLAB_GPUS:
            rows.append(
                {
                    "provider": "colab",
                    "type": gpu,
                    "kind": "gpu",
                    "flag": "--gpu",
                    "accelerator": gpu,
                    "is_default": colab_default == gpu,
                    "example": f"gbox colab spawn --gpu {gpu}",
                    "note": "",
                }
            )
        rows.append(
            {
                "provider": "colab",
                "type": "CPU",
                "kind": "cpu",
                "flag": "--gpu",
                "accelerator": "CPU",
                "is_default": colab_default == "CPU",
                "example": "gbox colab spawn --gpu CPU",
                "note": "",
            }
        )
        for tpu in COLAB_TPUS:
            rows.append(
                {
                    "provider": "colab",
                    "type": tpu,
                    "kind": "tpu",
                    "flag": "--tpu",
                    "accelerator": f"TPU-{tpu}",
                    "is_default": False,
                    "example": f"gbox colab spawn --tpu {tpu}",
                    "note": "",
                }
            )
    if prov in {None, "kaggle"}:
        for gpu in KAGGLE_GPUS:
            kind = "cpu" if gpu == "CPU" else "gpu"
            rows.append(
                {
                    "provider": "kaggle",
                    "type": gpu,
                    "kind": kind,
                    "flag": "--gpu",
                    "accelerator": KAGGLE_ACCELERATORS.get(gpu, gpu),
                    "is_default": kaggle_default == gpu,
                    "example": f"gbox kaggle spawn --gpu {gpu}",
                    "note": "Retired upstream; sessions run on a replacement GPU" if gpu == "P100" else "",
                }
            )
        for tpu in KAGGLE_TPUS:
            rows.append(
                {
                    "provider": "kaggle",
                    "type": tpu,
                    "kind": "tpu",
                    "flag": "--tpu",
                    "accelerator": KAGGLE_ACCELERATORS.get(tpu, tpu),
                    "is_default": False,
                    "example": f"gbox kaggle spawn --tpu {tpu}",
                    "note": "",
                }
            )
    return rows


def _render_gpus(prov: str | None, json_out: bool) -> None:
    cfg = load_config()
    rows = _gpu_rows(cfg, prov)
    if prov in {None, "lightning"} and not any(
        row["provider"] == "lightning" and row["is_default"] for row in rows
    ):
        err_console.print(
            f"[yellow]Warning:[/yellow] default_lightning_machine '{_safe_cell(short_name(redact_secrets(cfg.default_lightning_machine)))}' "
            "is not a supported type; run 'gbox config set default_lightning_machine <type>' or see 'gbox lightning gpus'."
        )
    if prov in {None, "colab"} and not any(
        row["provider"] == "colab" and row["is_default"] for row in rows
    ):
        err_console.print(
            f"[yellow]Warning:[/yellow] default_colab_gpu '{_safe_cell(short_name(redact_secrets(cfg.default_colab_gpu)))}' "
            "is not a supported type; run 'gbox config set default_colab_gpu <type>' or see 'gbox colab gpus'."
        )
    if prov in {None, "kaggle"} and not any(
        row["provider"] == "kaggle" and row["is_default"] for row in rows
    ):
        err_console.print(
            f"[yellow]Warning:[/yellow] default_kaggle_gpu '{_safe_cell(short_name(redact_secrets(cfg.default_kaggle_gpu)))}' "
            "is not a supported type; run 'gbox config set default_kaggle_gpu <type>' or see 'gbox kaggle gpus'."
        )
    if json_out:
        typer.echo(json.dumps(rows, indent=2, allow_nan=False))
        return

    table = Table(title="Available GPU, TPU & vCPU Types")
    table.add_column("Provider", style="bold cyan", no_wrap=True)
    table.add_column("Type", style="magenta", no_wrap=True)
    table.add_column("Kind", no_wrap=True)
    table.add_column("Flag", no_wrap=True)
    table.add_column("Accelerator", no_wrap=True)
    table.add_column("Default", no_wrap=True)
    table.add_column("Note", overflow="fold")
    for row in rows:
        table.add_row(
            _safe_cell(row["provider"]),
            _safe_cell(row["type"]),
            _safe_cell(row["kind"]),
            _safe_cell(row["flag"]),
            _safe_cell(row["accelerator"]),
            "[green]yes[/green]" if row["is_default"] else "[dim]-[/dim]",
            _safe_cell(row["note"]) if row["note"] else "[dim]-[/dim]",
        )
    console.print(table)
    spawn_ref = (
        f"`gbox {prov} spawn`"
        if prov
        else "`gbox lightning spawn` / `gbox colab spawn` / `gbox kaggle spawn`"
    )
    console.print("[dim]Canonical types accepted by:[/dim]")
    console.print(spawn_ref)
    console.print(
        "[dim]Live capacity varies by provider and account; run `gbox usage` for current quota.[/dim]"
    )
    examples: list[str] = []
    if prov in {None, "lightning"}:
        lightning_default_row = next(
            (row for row in rows if row["provider"] == "lightning" and row["is_default"]), None
        )
        examples.append(
            str(lightning_default_row["example"]) if lightning_default_row else "gbox lightning spawn --vcpu 4"
        )
    if prov in {None, "colab"}:
        colab_default_row = next(
            (row for row in rows if row["provider"] == "colab" and row["is_default"]), None
        )
        examples.append(
            str(colab_default_row["example"]) if colab_default_row else "gbox colab spawn --gpu T4"
        )
    if prov in {None, "kaggle"}:
        kaggle_default_row = next(
            (row for row in rows if row["provider"] == "kaggle" and row["is_default"]), None
        )
        examples.append(
            str(kaggle_default_row["example"]) if kaggle_default_row else "gbox kaggle spawn --gpu T4"
        )
    console.print("Examples: " + " · ".join(examples))


@app.command("gpus", hidden=True)
def _legacy_gpus(
    provider: Annotated[
        Optional[str],
        typer.Argument(help="Optional provider: 'colab', 'kaggle', or 'lightning' (all if omitted)"),
    ] = None,
    json_out: Annotated[
        bool, typer.Option("--json", help="Output available GPU types as JSON")
    ] = False,
) -> None:
    """List canonical GPU, TPU, and CPU/vCPU types accepted by provider spawn commands."""
    if provider is None:
        prov = None
    else:
        prov = provider.strip().lower()
        if prov not in {"colab", "kaggle", "lightning"}:
            err_console.print(
                f"[red]Unknown provider '{_safe_cell(short_name(redact_secrets(provider)))}'. Use 'colab', 'kaggle', or 'lightning'.[/red]"
            )
            raise typer.Exit(1)
    _render_gpus(prov, json_out)


def _make_gpus_command(prov: str):
    def _gpus_cmd(
        json_out: Annotated[
            bool, typer.Option("--json", help="Output available GPU types as JSON")
        ] = False,
    ) -> None:
        _render_gpus(prov, json_out)

    _gpus_cmd.__doc__ = f"List canonical GPU, TPU, and CPU/vCPU types accepted by `gbox {prov} spawn`."
    return _gpus_cmd


kaggle_app.command("gpus")(_make_gpus_command("kaggle"))
colab_app.command("gpus")(_make_gpus_command("colab"))
lightning_app.command("gpus")(_make_gpus_command("lightning"))


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True}, hidden=True)
@box_app.command("ssh", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def ssh(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Box name")],
) -> None:
    """Open an interactive SSH session (or run a remote command) on a box."""
    _require_lookup_name(name)
    boxes = load_boxes()
    rec = boxes.get(name)
    if not rec:
        err_console.print(
            f"[yellow]Note: {escape(repr(short_name(redact_secrets(name))))} is not in gbox state. Connecting via ssh directly.[/yellow]"
        )
    host = rec.ssh_host if rec else name
    cmd = ["ssh", "--", host, *ctx.args]
    try:
        os.execvp("ssh", cmd)
    except OSError as exc:
        _print_error(f"Could not run ssh: {exc}")
        raise typer.Exit(1)


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True}, hidden=True)
@box_app.command("rex", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def rex(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Box name (Rex host label)")],
) -> None:
    """Run a Superlogical Rex CLI command against a box (defaults to `ls`)."""
    _require_lookup_name(name)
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
    elif rec.provider == "lightning":
        ok, detail = stop_lightning(rec)
    else:
        ok, detail = True, ""
    return rec, ok, detail


def _print_error(message: object) -> None:
    cleaned = redact_secrets(_ANSI_MULTILINE_RE.sub("", str(message)))
    err_console.print(f"[bold red]Error:[/bold red] {escape(cleaned)}")


def _require_lookup_name(name: str) -> None:
    if not name.strip():
        _print_error("Box name cannot be empty.")
        raise typer.Exit(1)
    if name.startswith("-") or "\x00" in name:
        _print_error(f"Invalid box name {short_name(name)!r}.")
        raise typer.Exit(1)


@app.command("stop", hidden=True)
@box_app.command("rm")
def stop(
    name: Annotated[Optional[str], typer.Argument(help="Box name to remove")] = None,
    all_boxes: Annotated[bool, typer.Option("--all", "-a", help="Stop all managed boxes")] = False,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Remove local state even if remote stop reports an error"),
    ] = False,
) -> None:
    """Stop and remove a box; clean up its SSH config and Rex host registration."""
    if all_boxes and name is not None:
        err_console.print("[red]Provide a box name or --all, not both.[/red]")
        raise typer.Exit(1)
    boxes = load_boxes()
    if all_boxes:
        targets = list(boxes.values())
    elif name is not None:
        _require_lookup_name(name)
        rec = boxes.get(name)
        if not rec:
            err_console.print(
                f"[red]No managed box named {escape(repr(short_name(redact_secrets(name))))}. Run `gbox box ls` to see active boxes.[/red]"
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
        name_display = escape(short_name(rec.name))
        if remote_ok or force:
            remove_box(rec.name)
            if not remote_ok and rec.provider == "lightning":
                cleanup_lightning_local(rec)
            if remote_ok:
                console.print(f"[green]Stopped and cleaned up '{name_display}'.[/green]")
            else:
                safe_detail = escape(_ANSI_MULTILINE_RE.sub("", redact_secrets(detail)))
                console.print(
                    f"[yellow]Force-removed '{name_display}' locally (remote stop warning: {safe_detail}).[/yellow]"
                )
        else:
            had_error = True
            safe_detail = escape(_ANSI_MULTILINE_RE.sub("", redact_secrets(detail)))
            err_console.print(
                f"[red]Remote stop failed for '{name_display}': {safe_detail}[/red]\n"
                f"  Kept local record. Retry with `gbox box rm {name_display}` or `gbox box rm --force {name_display}`."
            )

    if had_error:
        raise typer.Exit(1)
    _maybe_autoupdate()


@app.command("prune", hidden=True)
@box_app.command("prune")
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
            console.print(f"[green]Reachable:[/green]   {escape(short_name(rec.name))} ({rec.provider})")
        else:
            console.print(f"[yellow]Unreachable:[/yellow] {escape(short_name(rec.name))} ({rec.provider})")
            stale.append(rec)

    if not stale:
        console.print("[green]All managed boxes are reachable.[/green]")
        return

    if not yes:
        console.print(
            f"\n[dim]Dry run: {len(stale)} unreachable box(es) found. "
            "Re-run with `gbox box prune --yes` to clean them up.[/dim]"
        )
        return

    with console.status(f"[yellow]Pruning {len(stale)} unreachable box(es)...[/yellow]"):
        with ThreadPoolExecutor(max_workers=min(6, len(stale))) as pool:
            results = list(pool.map(_stop_one, stale))

    pruned = 0
    had_error = False
    for rec, remote_ok, detail in results:
        name_display = escape(short_name(rec.name))
        if remote_ok:
            remove_box(rec.name)
            pruned += 1
            console.print(f"[yellow]Pruned '{name_display}'.[/yellow]")
        else:
            had_error = True
            err_console.print(
                f"[red]Remote stop failed for '{name_display}': {escape(_ANSI_MULTILINE_RE.sub('', redact_secrets(detail)))}[/red]\n"
                f"  Kept local record. Retry with `gbox box rm {name_display}` or `gbox box rm --force {name_display}`."
            )
    if pruned:
        _maybe_autoupdate()
    if had_error:
        raise typer.Exit(1)


@app.command("logs", hidden=True)
@box_app.command("log")
def logs(
    name: Annotated[str, typer.Argument(help="Box name")],
) -> None:
    """Print execution logs for a Kaggle box, or status info for Colab and Lightning boxes."""
    _require_lookup_name(name)
    boxes = load_boxes()
    rec = boxes.get(name)
    if not rec:
        _print_error(f"No managed box named {short_name(name)!r}.")
        raise typer.Exit(1)

    if rec.provider == "kaggle":
        try:
            output = fetch_kaggle_logs(rec)
            console.print(escape(_ANSI_MULTILINE_RE.sub("", output)) if output else "[dim](no logs yet)[/dim]")
        except (KaggleError, subprocess.SubprocessError, OSError) as exc:
            err_console.print(f"[red]{escape(_ANSI_MULTILINE_RE.sub('', redact_secrets(str(exc))))}[/red]")
            raise typer.Exit(1)
    elif rec.provider == "lightning":
        try:
            output = fetch_lightning_logs(rec)
            console.print(escape(_ANSI_MULTILINE_RE.sub("", redact_secrets(output))) if output else "[dim](no status data)[/dim]")
        except (LightningError, subprocess.SubprocessError, OSError) as exc:
            err_console.print(f"[red]{escape(_ANSI_MULTILINE_RE.sub('', redact_secrets(str(exc))))}[/red]")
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
            err_console.print(f"[red]{escape(_ANSI_MULTILINE_RE.sub('', redact_secrets(str(exc))))}[/red]")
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
            display = _safe_cell(f"tskey-...{val[-4:]}" if len(val) > 8 else "***")
        elif val == "" or val is None:
            display = "[dim](unset)[/dim]"
        else:
            display = _safe_cell(val)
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
        err_console.print(f"[red]Unknown key '{_safe_cell(key)}'. Valid keys: {valid}[/red]")
        raise typer.Exit(1)

    cfg = load_config()
    current = getattr(cfg, key)
    try:
        if isinstance(current, int):
            try:
                typed_val: str | int = int(value)
            except ValueError:
                raise ValueError(f"{key} expects an integer.") from None
            if not 0 <= typed_val <= MAX_IDLE_MINS:
                raise ValueError(f"{key} must be between 0 and {MAX_IDLE_MINS}.")
        else:
            typed_val = value.strip()
            if key == "default_transport" and typed_val not in VALID_TRANSPORTS:
                raise ValueError(f"Invalid {key}. Choose from: {', '.join(sorted(VALID_TRANSPORTS))}.")
            if key == "default_colab_gpu" and typed_val.upper() not in (VALID_COLAB_GPUS | {"CPU"}):
                raise ValueError(f"Invalid {key}. Choose from: CPU, {', '.join(sorted(VALID_COLAB_GPUS))}.")
            if key == "default_kaggle_gpu" and typed_val.upper() not in VALID_KAGGLE_GPUS:
                raise ValueError(f"Invalid {key}. Choose from: {', '.join(sorted(VALID_KAGGLE_GPUS))}.")
            if key == "default_lightning_machine":
                try:
                    resolve_lightning_machine(typed_val, None)
                except LightningError as exc:
                    raise ValueError(f"Invalid {key}: {exc}") from None
            if key == "lightning_teamspace":
                typed_val = validate_lightning_teamspace(value)
            if key == "ssh_key" and typed_val != "":
                typed_val = validate_ssh_key_setting(typed_val)
            if key == "tailscale_auth_key" and not re.fullmatch(r"tskey-[A-Za-z0-9_-]+", value):
                raise ValueError("tailscale_auth_key must start with tskey- and contain no whitespace or control characters.")
            if key == "tailnet_domain":
                try:
                    typed_val = validate_hostname(value)
                    if typed_val != value.removesuffix("."):
                        raise ValueError
                except ValueError:
                    raise ValueError("tailnet_domain must be a DNS hostname without whitespace.") from None
            if key == "rex_channel":
                typed_val = validate_rex_channel(typed_val)
    except ValueError as exc:
        _print_error(exc)
        raise typer.Exit(1)

    setattr(cfg, key, typed_val)
    _save_config_or_exit(cfg)
    if key == "ssh_key" and typed_val == "":
        console.print("[green]Reset ssh_key to auto-detection.[/green]")
    else:
        shown = "***" if key == "tailscale_auth_key" else escape(_ANSI_CTRL_RE.sub("", str(typed_val)))
        console.print(f"[green]Set {key} = {shown}[/green]")
    _maybe_autoupdate()


@config_app.command("unset")
def config_unset(
    key: Annotated[str, typer.Argument(help="Config key to reset")],
) -> None:
    """Reset a gbox configuration value to its default."""
    if key not in GboxConfig.__dataclass_fields__:
        valid = ", ".join(GboxConfig.__dataclass_fields__)
        err_console.print(f"[red]Unknown key '{_safe_cell(key)}'. Valid keys: {valid}[/red]")
        raise typer.Exit(1)
    cfg = load_config()
    default_val = getattr(GboxConfig(), key)
    setattr(cfg, key, default_val)
    _save_config_or_exit(cfg)
    console.print(f"[green]Reset {key} to default ({default_val!r})[/green]")
    _maybe_autoupdate()


def _save_config_or_exit(cfg: GboxConfig) -> None:
    try:
        if os.environ.get("HOME") == "":
            raise OSError("HOME is empty.")
        save_config(cfg)
    except OSError as exc:
        _print_error(f"Could not save config: {exc}")
        raise typer.Exit(1)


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


def _finite_num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _query_lightning_usage() -> dict[str, object]:
    cfg = load_config()
    return query_lightning_usage(effective_lightning_teamspace(cfg))


def _render_usage(prov: str | None) -> None:
    want_colab = prov in {None, "colab"}
    want_kaggle = prov in {None, "kaggle"}
    want_lightning = prov in {None, "lightning"}

    colab_res: tuple[list[tuple[str, str]], str | None] = ([], None)
    kaggle_res: tuple[list[dict[str, str]], str | None] = ([], None)
    lightning_res: dict[str, object] = {}

    with console.status("[cyan]Querying usage & quotas...[/cyan]"):
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_colab = pool.submit(_query_colab_usage) if want_colab else None
            f_kaggle = pool.submit(_query_kaggle_quota) if want_kaggle else None
            f_lightning = pool.submit(_query_lightning_usage) if want_lightning else None
            if f_colab:
                colab_res = f_colab.result()
            if f_kaggle:
                kaggle_res = f_kaggle.result()
            if f_lightning:
                lightning_res = f_lightning.result()

    if want_colab:
        rows, err = colab_res
        ctable = Table(title="Google Colab Usage")
        ctable.add_column("Metric", style="bold cyan")
        ctable.add_column("Value")
        if err:
            ctable.add_row("Error", f"[red]{_safe_cell(redact_secrets(err))}[/red]")
        elif rows:
            for k, v in rows:
                ctable.add_row(_safe_cell(k), _safe_cell(v))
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
            ktable.add_row("Error", "-", "-", "-", f"[red]{_safe_cell(redact_secrets(kerr))}[/red]")
        elif krows:
            for r in krows:
                ktable.add_row(
                    _safe_cell(r["resource"]),
                    _safe_cell(r["used"]),
                    _safe_cell(r["remaining"]),
                    _safe_cell(r["total"]),
                    _safe_cell(r["refreshAt"]),
                )
        else:
            ktable.add_row("-", "-", "-", "-", "[dim]No quota data returned[/dim]")
        console.print(ktable)

    if want_lightning:
        studios = lightning_res.get("studios", [])
        studios_error = lightning_res.get("studios_error")
        stable = Table(title="Lightning AI Studios")
        stable.add_column("Studio", style="bold cyan")
        stable.add_column("Status")
        stable.add_column("Machine", style="magenta")
        stable.add_column("Auto Sleep")
        if studios_error:
            stable.add_row("Error", "-", "-", f"[red]{_safe_cell(studios_error)}[/red]")
        elif isinstance(studios, list) and studios:
            for row in studios:
                if not isinstance(row, dict):
                    continue
                auto_sleep = row.get("auto_sleep")
                auto_time = row.get("auto_sleep_time")
                if auto_sleep is False:
                    sleep_label = "off"
                elif isinstance(auto_time, (int, float)) and auto_time > 0:
                    sleep_label = f"{int(auto_time) // 60}m"
                else:
                    sleep_label = "on" if auto_sleep else "-"
                stable.add_row(
                    _safe_cell(row.get("name") or "-"),
                    _safe_cell(row.get("status") or "-"),
                    _safe_cell(row.get("machine") or "-"),
                    _safe_cell(sleep_label),
                )
        else:
            stable.add_row("-", "-", "-", "[dim]No studios returned[/dim]")
        console.print(stable)

        credits = lightning_res.get("credits", [])
        credits_error = lightning_res.get("credits_error")
        activity = lightning_res.get("activity")
        if isinstance(activity, dict) and not credits and not credits_error:
            org = _safe_cell(activity.get("org") or "-")
            since = _safe_cell(str(activity.get("period_start") or "")[:10] or "-")
            atable = Table(title=f"Lightning AI Billing Activity ({org}, since {since})")
            atable.add_column("Resource", style="bold cyan")
            atable.add_column("Type")
            atable.add_column("Time", justify="right")
            atable.add_column("Cost", justify="right")
            atable.add_column("Saved", justify="right", style="green")
            usage_rows = activity.get("usage")
            if isinstance(usage_rows, list) and usage_rows:
                for row in usage_rows:
                    if not isinstance(row, dict):
                        continue
                    secs = _finite_num(row.get("billed_time_seconds"))
                    if secs is not None and secs >= 3600:
                        time_label = f"{int(secs) // 3600}h {(int(secs) % 3600) // 60}m"
                    elif secs is not None and secs >= 60:
                        time_label = f"{int(secs) // 60}m {int(secs) % 60}s"
                    elif secs is not None and secs >= 0:
                        time_label = f"{int(secs)}s"
                    else:
                        time_label = "-"
                    cost = _finite_num(row.get("cost"))
                    saved = _finite_num(row.get("saved_cost"))
                    atable.add_row(
                        _safe_cell(row.get("resource_name") or "-"),
                        _safe_cell(row.get("resource_type") or "-"),
                        _safe_cell(time_label),
                        "-" if cost is None else f"${cost:.2f}",
                        "-" if saved is None else f"${saved:.2f}",
                    )
            else:
                atable.add_row("-", "-", "-", "-", "[dim]No activity this month[/dim]")
            total_cost = _finite_num(activity.get("total_cost"))
            total_saved = _finite_num(activity.get("total_saved_cost"))
            atable.add_row(
                "[bold]Total[/bold]",
                "",
                "",
                "-" if total_cost is None else f"[bold]${total_cost:.2f}[/bold]",
                "-" if total_saved is None else f"[bold]${total_saved:.2f}[/bold]",
            )
            console.print(atable)
            if activity.get("has_more"):
                console.print("[dim]Showing first page of billing activity.[/dim]")
        else:
            lctable = Table(title="Lightning AI Monthly Credits")
            lctable.add_column("Period", style="bold cyan")
            lctable.add_column("Purchased", justify="right")
            lctable.add_column("Remaining", justify="right", style="green")
            if credits_error:
                lctable.add_row("Error", "-", f"[red]{_safe_cell(credits_error)}[/red]")
            elif isinstance(credits, list) and credits:
                for row in credits:
                    if not isinstance(row, dict):
                        continue
                    period = str(row.get("period_start") or "")[:10] or "-"
                    purchased = row.get("total_credits_purchased")
                    remaining = row.get("total_credits_remaining")
                    lctable.add_row(
                        _safe_cell(period),
                        "-" if purchased is None else _safe_cell(purchased),
                        "-" if remaining is None else _safe_cell(remaining),
                    )
            else:
                lctable.add_row("-", "-", "[dim]No credit data returned[/dim]")
            console.print(lctable)


@app.command()
def usage(
    provider: Annotated[
        Optional[str],
        typer.Argument(help="Optional provider: 'colab', 'kaggle', or 'lightning' (all if omitted)"),
    ] = None,
) -> None:
    """Show current compute quota and usage for Google Colab, Kaggle, and Lightning AI."""
    if provider is None:
        prov = None
    else:
        prov = provider.strip().lower()
        if prov not in {"colab", "kaggle", "lightning"}:
            err_console.print(
                f"[red]Unknown provider '{_safe_cell(short_name(redact_secrets(provider)))}'. Use 'colab', 'kaggle', or 'lightning'.[/red]"
            )
            raise typer.Exit(1)
    _render_usage(prov)


def _make_usage_command(prov: str):
    def _usage_cmd() -> None:
        _render_usage(prov)

    _usage_cmd.__doc__ = f"Show current compute usage for {prov.capitalize()}."
    return _usage_cmd


kaggle_app.command("usage")(_make_usage_command("kaggle"))
colab_app.command("usage")(_make_usage_command("colab"))
lightning_app.command("usage")(_make_usage_command("lightning"))


@app.command()
def doctor() -> None:
    """Check local prerequisites (rex, colab, kaggle, lightning, cloudflared, SSH keys, Tailscale)."""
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
        table.add_row("Rex CLI", "[green]OK[/green]", _safe_cell(f"{ver} ({rex_bin}){extra}"))
    else:
        table.add_row("Rex CLI", "[red]MISSING[/red]", "Install Rex.app or symlink `rex` to ~/.local/bin")

    colab_bin = shutil.which("colab")
    table.add_row(
        "Colab CLI",
        "[green]OK[/green]" if colab_bin else "[red]MISSING[/red]",
        _safe_cell(colab_bin) if colab_bin else "uv tool install google-colab-cli",
    )

    kaggle_bin = shutil.which("kaggle")
    if kaggle_bin:
        try:
            k_user = detect_kaggle_username()
            table.add_row("Kaggle CLI", "[green]OK[/green]", _safe_cell(f"{kaggle_bin} (user: {k_user})"))
        except KaggleError as exc:
            table.add_row("Kaggle CLI", "[yellow]WARN[/yellow]", _safe_cell(redact_secrets(str(exc))))
    else:
        table.add_row("Kaggle CLI", "[red]MISSING[/red]", "uv tool install kaggle")

    lightning_bin = shutil.which("lightning")
    if lightning_bin:
        l_ver = lightning_version() or "installed"
        l_auth_ok, l_auth_detail = lightning_auth_status()
        l_teamspace = effective_lightning_teamspace(cfg)
        l_key = "ssh key ready" if lightning_ssh_key_ready() else "ssh key missing"
        l_extra = f"teamspace: {l_teamspace}" if l_teamspace else "teamspace: unset"
        table.add_row(
            "Lightning CLI",
            "[green]OK[/green]" if l_auth_ok else "[yellow]WARN[/yellow]",
            _safe_cell(f"{l_ver} ({lightning_bin}) · {l_auth_detail} · {l_key} · {l_extra}"),
        )
    else:
        table.add_row(
            "Lightning CLI",
            "[red]MISSING[/red]",
            "brew install lightning-ai/tap/lightning (or lightning.ai/cli/install.sh)",
        )

    cf_bin = shutil.which("cloudflared")
    table.add_row(
        "cloudflared",
        "[green]OK[/green]" if cf_bin else "[yellow]OPTIONAL[/yellow]",
        _safe_cell(cf_bin) if cf_bin else "brew install cloudflared (needed for zero-secret Kaggle SSH)",
    )

    try:
        pub = cfg.resolved_ssh_pubkey()
        table.add_row("SSH Key", "[green]OK[/green]", _safe_cell(pub))
    except FileNotFoundError as exc:
        table.add_row("SSH Key", "[red]MISSING[/red]", _safe_cell(exc))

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
