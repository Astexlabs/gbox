"""Tests for the background gbox update checker."""

import json
import subprocess
import urllib.error
from pathlib import Path
from unittest.mock import Mock

import pytest

from gbox import updater


@pytest.fixture(autouse=True)
def _enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(updater.DISABLE_ENV, raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(updater, "_under_pytest", lambda: False)
    monkeypatch.setattr(updater, "is_local_install", lambda: False)


@pytest.mark.parametrize(
    ("latest", "current", "expected"),
    [
        ("0.2.0", "0.1.0", True),
        ("0.1.0", "0.1.0", False),
        ("v0.1.0", "0.1.0", False),
        ("0.1", "0.1.0", False),
        ("0.0.9", "0.1.0", False),
        ("1.0.0", "0.9.9", True),
    ],
)
def test_is_newer(latest: str, current: str, expected: bool) -> None:
    assert updater.is_newer(latest, current) is expected


def test_should_check_throttle(tmp_path: Path) -> None:
    state = tmp_path / "update-state.json"
    assert updater.should_check(now=1000.0, state_file=state) is True
    state.write_text(json.dumps({"last_check": 999.0, "last_version": "0.1.0"}), encoding="utf-8")
    assert updater.should_check(now=1000.0, state_file=state) is False
    assert updater.should_check(now=999.0 + updater.CHECK_INTERVAL_SECONDS, state_file=state) is True
    state.write_text("{not json", encoding="utf-8")
    assert updater.should_check(now=1000.0, state_file=state) is True


def test_should_check_disabled_envs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "update-state.json"
    monkeypatch.setenv(updater.DISABLE_ENV, "1")
    assert updater.should_check(now=1000.0, state_file=state) is False
    monkeypatch.delenv(updater.DISABLE_ENV)
    monkeypatch.setenv("CI", "true")
    assert updater.should_check(now=1000.0, state_file=state) is False
    monkeypatch.delenv("CI")
    monkeypatch.setattr(updater, "_under_pytest", lambda: True)
    assert updater.should_check(now=1000.0, state_file=state) is False


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        return self._body if size < 0 else self._body[:size]


def _fake_urlopen(releases_body: bytes | None, main_body: str | None, commit_sha: str | None = None):
    def fake(request, timeout=None):
        url = request.full_url
        if "releases" in url:
            if releases_body is None:
                raise urllib.error.HTTPError(url, 404, "not found", {}, None)
            return _FakeResponse(releases_body)
        if "commits/" in url:
            if commit_sha is None:
                raise urllib.error.HTTPError(url, 404, "not found", {}, None)
            return _FakeResponse(json.dumps({"sha": commit_sha}).encode())
        if main_body is None:
            raise urllib.error.HTTPError(url, 404, "not found", {}, None)
        return _FakeResponse(main_body.encode())

    return fake


def test_fetch_latest_version_from_release_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        updater._HTTPS_OPENER,
        "open",
        _fake_urlopen(json.dumps({"tag_name": "v0.2.0"}).encode(), None),
    )
    assert updater.fetch_latest_version() == "0.2.0"


def test_fetch_latest_version_falls_back_to_main(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = "a" * 40
    monkeypatch.setattr(
        updater._HTTPS_OPENER,
        "open",
        _fake_urlopen(None, '__version__ = "0.3.1"\n', commit_sha=sha),
    )
    assert updater.fetch_latest_ref() == ("0.3.1", sha)


def test_fetch_latest_version_none_when_both_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater._HTTPS_OPENER, "open", _fake_urlopen(None, None))
    assert updater.fetch_latest_version() is None


def _proc(returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr="")


def test_check_and_update_throttled(tmp_path: Path) -> None:
    state = tmp_path / "update-state.json"
    state.write_text(json.dumps({"last_check": 999.0, "last_version": "0.1.0"}), encoding="utf-8")
    fetch = Mock(return_value="9.9.9")
    result = updater.check_and_update(
        current_version="0.1.0", fetch_latest=fetch, run_install=lambda: _proc(), now=1000.0, state_file=state
    )
    assert result == "throttled"
    fetch.assert_not_called()


def test_check_and_update_current(tmp_path: Path) -> None:
    state = tmp_path / "update-state.json"
    install = Mock(return_value=_proc())
    result = updater.check_and_update(
        current_version="0.1.0",
        fetch_latest=lambda: "0.1.0",
        run_install=install,
        now=1000.0,
        state_file=state,
    )
    assert result == "current"
    install.assert_not_called()
    assert json.loads(state.read_text(encoding="utf-8")) == {"last_check": 1000.0, "last_version": "0.1.0"}


def test_check_and_update_unavailable(tmp_path: Path) -> None:
    result = updater.check_and_update(
        current_version="0.1.0",
        fetch_latest=lambda: None,
        run_install=lambda: _proc(),
        now=1000.0,
        state_file=tmp_path / "s.json",
    )
    assert result == "unavailable"


def test_check_and_update_updated_notifies_loader(tmp_path: Path) -> None:
    events: list[tuple] = []

    def on_start(latest: str):
        events.append(("start", latest))
        return lambda ok, ver: events.append(("stop", ok, ver))

    result = updater.check_and_update(
        current_version="0.1.0",
        fetch_latest=lambda: "0.2.0",
        run_install=lambda: _proc(0),
        now=1000.0,
        state_file=tmp_path / "s.json",
        on_update_start=on_start,
    )
    assert result == "updated"
    assert events == [("start", "0.2.0"), ("stop", True, "0.2.0")]


@pytest.mark.parametrize("install", [lambda: _proc(1), Mock(side_effect=OSError("no uv"))])
def test_check_and_update_failed_notifies_loader(tmp_path: Path, install) -> None:
    events: list[tuple] = []

    def on_start(latest: str):
        events.append(("start", latest))
        return lambda ok, ver: events.append(("stop", ok, ver))

    result = updater.check_and_update(
        current_version="0.1.0",
        fetch_latest=lambda: "0.2.0",
        run_install=install,
        now=1000.0,
        state_file=tmp_path / "s.json",
        on_update_start=on_start,
    )
    assert result == "failed"
    assert events == [("start", "0.2.0"), ("stop", False, "0.2.0")]


def test_local_install_disables_autoupdate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater, "is_local_install", lambda: True)
    assert updater.update_disabled() is True
    assert updater.should_check(now=1000.0, state_file=tmp_path / "s.json") is False


def test_check_and_update_never_downgrades_newer_local_version(tmp_path: Path) -> None:
    install = Mock(return_value=_proc())
    result = updater.check_and_update(
        current_version="0.2.0",
        fetch_latest=lambda: "0.1.0",
        run_install=install,
        now=1000.0,
        state_file=tmp_path / "s.json",
    )
    assert result == "current"
    install.assert_not_called()
