"""~/.letitcook holds the brain's control socket, so it must stay private (0700)."""

import pytest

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


def test_cli_then_brain_works_on_a_fresh_home(home):
    TaskStore(home / ".letitcook" / "tasks.sqlite").close()
    assert socket_path(8785) == home / ".letitcook" / "control-8785.sock"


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
