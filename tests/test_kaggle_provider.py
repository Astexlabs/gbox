"""Tests for Kaggle provider quota checks and acquisition failure guidance."""

import subprocess
from pathlib import Path

import pytest

from gbox.config import GboxConfig
from gbox.providers import kaggle as kp

QUOTA_TABLE = (
    "resource  used   remaining  total   refreshAt\n"
    "--------  -----  ---------  ------  -------------------------\n"
    "GPU       0.00h  30.00h     30.00h  2026-12-12T00:00:00+00:00\n"
    "TPU       0.00h  20.00h     20.00h  2026-12-12T00:00:00+00:00\n"
)
QUOTA_ZERO_GPU = QUOTA_TABLE.replace("30.00h     30.00h", "0.00h      30.00h")


def _proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def _stub_spawn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    quota_text: str,
    *,
    logs_raises: bool = False,
    status_text: str = 'tester/gbox-test-box has status "KernelWorkerStatus.QUEUED"',
) -> tuple[GboxConfig, list[list[str]]]:
    key = tmp_path / "id_ed25519"
    key.write_text("private-key", encoding="utf-8")
    Path(f"{key}.pub").write_text("ssh-ed25519 AAAA test", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args == ["quota"]:
            return _proc(quota_text)
        if args[:2] == ["kernels", "push"]:
            return _proc("pushed")
        if args[:2] == ["kernels", "status"]:
            return _proc(status_text)
        if args[:2] == ["kernels", "logs"]:
            if logs_raises:
                raise subprocess.TimeoutExpired("kaggle", 30)
            return _proc("[gbox] starting sshd...\n[gbox] waiting for tunnel")
        if args[:2] == ["kernels", "delete"]:
            return _proc("deleted")
        return _proc("")

    monkeypatch.setattr(kp, "_run_kaggle", fake_run)
    monkeypatch.setattr(kp, "require_kaggle_binary", lambda: "/bin/kaggle")
    monkeypatch.setattr(kp, "detect_kaggle_username", lambda: "tester")
    monkeypatch.setattr(kp.shutil, "which", lambda _name: "/bin/cloudflared")
    monkeypatch.setattr(kp, "poll_ntfy_rendezvous", lambda *args, **kwargs: None)
    monkeypatch.setattr(kp, "remove_ssh_block", lambda _name: None)
    monkeypatch.setattr(kp, "unregister_host", lambda _name: None)
    return GboxConfig(ssh_key=str(key)), calls


def test_parse_kaggle_quota() -> None:
    assert kp._parse_kaggle_quota(QUOTA_TABLE, "GPU") == ("30.00h", "2026-12-12T00:00:00+00:00")
    assert kp._parse_kaggle_quota(QUOTA_TABLE, "tpu") == ("20.00h", "2026-12-12T00:00:00+00:00")
    assert kp._parse_kaggle_quota(QUOTA_ZERO_GPU, "GPU") == ("0.00h", "2026-12-12T00:00:00+00:00")
    assert kp._parse_kaggle_quota("", "GPU") is None
    assert kp._quota_is_zero("0.00h")
    assert kp._quota_is_zero("0h")
    assert not kp._quota_is_zero("30.00h")
    assert not kp._quota_is_zero("unknown")


@pytest.mark.parametrize(
    ("last_state", "cause_fragment", "try_fragment"),
    [
        (
            'tester/gbox-test-box has status "KernelWorkerStatus.QUEUED"',
            "stayed queued",
            "gbox kaggle spawn test-box",
        ),
        (
            'tester/gbox-test-box has status "KernelWorkerStatus.RUNNING"',
            "never signalled ready",
            "gbox kaggle spawn test-box",
        ),
        ("", "never reported a status", "gbox kaggle spawn test-box"),
        ('tester/gbox-test-box has status "KernelWorkerStatus.PENDING"', "did not become ready", "gbox kaggle spawn test-box"),
    ],
)
def test_kaggle_wait_hint(last_state: str, cause_fragment: str, try_fragment: str) -> None:
    cause, try_hint = kp._kaggle_wait_hint(last_state, "test-box")
    assert cause_fragment in cause
    assert try_fragment in try_hint


def test_spawn_kaggle_quota_exhausted_fails_before_push(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls = _stub_spawn(monkeypatch, tmp_path, QUOTA_ZERO_GPU)
    with pytest.raises(kp.KaggleError) as caught:
        kp.spawn_kaggle(name="test-box", cfg=cfg, gpu="T4")
    msg = str(caught.value)
    assert "Kaggle GPU quota exhausted: 0.00h remaining" in msg
    assert "gbox kaggle usage" in msg
    assert "gbox kaggle spawn test-box --gpu CPU" in msg
    assert not any(args[:2] == ["kernels", "push"] for args in calls)


def test_spawn_kaggle_timeout_keeps_original_error_with_hints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls = _stub_spawn(monkeypatch, tmp_path, QUOTA_TABLE)
    messages: list[str] = []
    with pytest.raises(kp.KaggleError) as caught:
        kp.spawn_kaggle(
            name="test-box", cfg=cfg, gpu="T4", boot_timeout=0, on_status=messages.append
        )
    msg = str(caught.value)
    assert msg.startswith(
        "Timed out after 0s waiting for Kaggle kernel 'tester/gbox-test-box' to become ready."
    )
    assert "Last Kaggle status: never reported" in msg
    assert "rolled back (delete attempted)" in msg
    assert "`kaggle kernels status tester/gbox-test-box` will not find it" in msg
    assert "gbox kaggle spawn test-box" in msg
    assert "[gbox] waiting for tunnel" in msg
    assert "Check status with" not in msg
    assert any(
        "Kaggle GPU quota: 30.00h remaining (refreshes 2026-12-12T00:00:00+00:00)" == m
        for m in messages
    )
    assert any(args[:2] == ["kernels", "delete"] for args in calls)


def test_spawn_kaggle_timeout_reports_queued_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, _calls = _stub_spawn(monkeypatch, tmp_path, QUOTA_TABLE)
    monkeypatch.setattr(kp.time, "sleep", lambda _seconds: None)
    with pytest.raises(kp.KaggleError) as caught:
        kp.spawn_kaggle(name="test-box", cfg=cfg, gpu="T4", boot_timeout=1)
    msg = str(caught.value)
    assert 'Last Kaggle status: tester/gbox-test-box has status "KernelWorkerStatus.QUEUED"' in msg
    assert "stayed queued" in msg
    assert "gbox kaggle usage" in msg


def test_spawn_kaggle_timeout_survives_logs_fetch_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls = _stub_spawn(monkeypatch, tmp_path, QUOTA_TABLE, logs_raises=True)
    with pytest.raises(kp.KaggleError) as caught:
        kp.spawn_kaggle(name="test-box", cfg=cfg, gpu="T4", boot_timeout=0)
    msg = str(caught.value)
    assert msg.startswith(
        "Timed out after 0s waiting for Kaggle kernel 'tester/gbox-test-box' to become ready."
    )
    assert "Last Kaggle status: never reported" in msg
    assert "rolled back (delete attempted)" in msg
    assert "(no logs captured)" in msg
    assert any(args[:2] == ["kernels", "delete"] for args in calls)


def test_spawn_kaggle_unexpected_end_survives_logs_fetch_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg, calls = _stub_spawn(
        monkeypatch,
        tmp_path,
        QUOTA_TABLE,
        logs_raises=True,
        status_text='tester/gbox-test-box has status "KernelWorkerStatus.ERROR"',
    )
    monkeypatch.setattr(kp.time, "sleep", lambda _seconds: None)
    with pytest.raises(kp.KaggleError) as caught:
        kp.spawn_kaggle(name="test-box", cfg=cfg, gpu="T4", boot_timeout=30)
    msg = str(caught.value)
    assert "ended unexpectedly" in msg
    assert "rolled back (delete attempted)" in msg
    assert "(no logs captured)" in msg
    assert any(args[:2] == ["kernels", "delete"] for args in calls)
