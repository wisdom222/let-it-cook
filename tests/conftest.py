"""Each test has its own acting lock."""

import pytest


@pytest.fixture(autouse=True)
def _acting_lock_per_test(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """A live brain takes the acting lock (safety/acting.py): each test gets
    its own, never the one in the real home folder."""
    from letitcook.safety import acting

    path = tmp_path_factory.mktemp("acting") / acting.FILE_NAME
    monkeypatch.setattr(acting, "lock_path", lambda: path)
