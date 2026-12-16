"""Status probes have bounded time and memory even with a noisy CLI."""

from __future__ import annotations

import sys
import time
import tracemalloc

import pytest

from letitcook import accounts


@pytest.mark.parametrize(
    "script",
    [
        "import time; time.sleep(10)",
        "import os,time; os.close(1); os.close(2); time.sleep(10)",
        "import os\nwhile True: os.write(1, b'x'*8192)",
    ],
)
def test_run_status_stops_a_timed_out_child(tmp_path, script):
    start = time.monotonic()
    assert accounts.run_status([sys.executable, "-c", script], {}, str(tmp_path), timeout=0.2) is None
    assert time.monotonic() - start < 5


def test_drain_output_but_retain_only_the_prefix(tmp_path):
    script = "import sys; sys.stderr.buffer.write(b'x' * (8 * 1024**2)); sys.exit(17)"
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        result = accounts.run_status([sys.executable, "-c", script], {}, str(tmp_path))
        assert result == (17, "x" * accounts.LIMIT)
        if not tracing:
            assert tracemalloc.get_traced_memory()[1] < 2 * 1024**2
    finally:
        if not tracing:
            tracemalloc.stop()


def test_unavailable_executable(tmp_path):
    assert accounts.run_status([str(tmp_path / "not-installed")], {}, str(tmp_path)) is None
