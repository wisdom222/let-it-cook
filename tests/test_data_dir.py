"""~/.letitcook holds the brain's control socket, so it must stay private (0700)."""

import os
from pathlib import Path

import pytest

from ws_test_server import socket_dir

from letitcook.server import socket_path
from letitcook.tasks import TaskStore


def mode(path):
    return path.stat().st_mode & 0o777


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_task_store_creates_a_private_data_dir(home):
    TaskStore(home / ".letitcook" / "tasks.sqlite").close()
    assert mode(home / ".letitcook") == 0o700


@pytest.mark.parametrize("size", [103, 104])
def test_mac_control_path_counts_encoded_bytes(monkeypatch, size):
    with socket_dir() as root:
        prefix = Path(root) / "语音助手"
        extra = size - len(os.fsencode(prefix / ".letitcook" / "control-8785.sock"))
        home = Path(str(prefix) + "x" * extra)
        monkeypatch.setenv("HOME", str(home))
        TaskStore(home / ".letitcook" / "tasks.sqlite").close()
        path = socket_path(8785)
        assert len(os.fsencode(path)) <= 103
        assert (path == home / ".letitcook" / "control-8785.sock") == (size == 103)
        assert mode(path.parent) == 0o700
        assert socket_path(8785) == path != socket_path(8786)


def test_long_homes_keep_independent_control_sockets(monkeypatch, tmp_path):
    def endpoint(name):
        home = tmp_path / ("测试" * 22 + name)
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        return socket_path(8785)

    assert endpoint("A") != endpoint("B")
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    link = tmp_path / "alias"
    link.symlink_to(shared)
    for directory in (shared, link):
        monkeypatch.setattr(os, "confstr", lambda _, d=directory: str(d))
        with pytest.raises(PermissionError):
            socket_path(8785)
    assert mode(shared) == 0o755


def test_brain_tightens_a_dir_others_could_only_read(home):
    (home / ".letitcook").mkdir(mode=0o755)
    (home / ".letitcook").chmod(0o755)
    socket_path(8785)
    assert mode(home / ".letitcook") == 0o700


def test_control_channel_does_not_follow_or_chmod_a_redirected_directory(home):
    other = home / "elsewhere"
    other.mkdir()
    other.chmod(0o755)
    (home / ".letitcook").symlink_to(other)
    with pytest.raises(PermissionError):
        socket_path(8785)
    assert mode(other) == 0o755


@pytest.mark.parametrize("unsafe", [0o775, 0o777, 0o757])
def test_brain_still_refuses_a_dir_others_could_write(home, unsafe):
    (home / ".letitcook").mkdir()
    (home / ".letitcook").chmod(unsafe)
    with pytest.raises(PermissionError):
        socket_path(8785)
    assert mode(home / ".letitcook") == unsafe
