"""Check the safety gate for superlinear growth on repeated input."""

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from letitcook.safety import gate as g

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "tests/fixtures/backtracking.json").read_text(encoding="utf-8")
)
CHECKS = {
    "deny": lambda t: g.dangerous_text(g.normalize_for_deny(t)),
}
# Below this a timing is mostly noise, so growth is not judged on it.
FLOOR_MS = 0.5
# Linear growth doubles the time when the input doubles; quadratic is 4x.
MAX_RATIO = 3.0
# Python 3.11 to 3.13 on an M-series Mac: the slowest unit takes about 2.5 ms.
CAP_MS = 10.0
# A search this slow at a small size is exponential: fail before larger ones.
ABORT_MS = 200.0


def _ms(check, text: str, runs: int = 5) -> float:
    best = float("inf")
    for _ in range(runs):
        start = time.perf_counter()
        check(text)
        best = min(best, time.perf_counter() - start)
    return best * 1000


# Best-of runs for each try: a pair or a cap time fails only when every try
# fails (other work on the machine makes single timings noisy).
TRIES = (5, 15, 31)


def _grows(check, small: str, big: str):
    """The two timings when the bigger text grows faster than linear on every try."""
    last = None
    for runs in TRIES:
        s, b = _ms(check, small, runs), _ms(check, big, runs)
        if not (b > FLOOR_MS and b > MAX_RATIO * max(s, FLOOR_MS / 2)):
            return None
        last = (s, b)
    return last


def _whole(prefix: str, unit: str, length: int) -> str:
    """The prefix and as many whole units as fit in length characters (a cut
    unit can end in a match, which answers early and hides the growth)."""
    return prefix + unit * max(1, (length - len(prefix)) // len(unit))


# Python cannot interrupt a running regex, so the sweep runs in a child
# process. The child says "ready" once it has imported the gate (a cold start
# on a CI runner takes seconds and is not a case), names each case before it
# starts and times it itself: a case over CASE_S fails with its time. A case
# that never answers is exponential: after STALL_S of silence the test stops
# the child and fails with that case.
STARTUP_S = 120.0
CASE_S = 10.0
STALL_S = 120.0


def _sweep(say) -> None:
    say("ready")
    for prefix in DATA["prefixes"]:
        for unit in DATA["units"]:
            for name, check in CHECKS.items():
                label = f"{name} {prefix!a} + {unit!a}"
                say(f"case {label}")
                start = time.perf_counter()
                aborted = next((n for n in DATA["sizes"] if _ms(check, prefix + unit * n, 1) > ABORT_MS), None)
                if aborted is not None:
                    say(f"slow {label} x {aborted}: over {ABORT_MS} ms")
                    continue
                small_n, big_n = DATA["sizes"][-2:]
                pairs = [(prefix + unit * small_n, prefix + unit * big_n, "x 40 to x 80")]
                half_text = _whole(prefix, unit, DATA["cap"] // 2)
                cap_text = _whole(prefix, unit, DATA["cap"])
                # Only runs with the same answer compare: a match ends early.
                if bool(check(half_text)) == bool(check(cap_text)):
                    pairs.append((half_text, cap_text, "half cap to cap"))
                for small, big, what in pairs:
                    grown = _grows(check, small, big)
                    if grown:
                        say(f"slow {label}: {what} {grown[0]:.2f} -> {grown[1]:.2f} ms")
                if all(_ms(check, cap_text, runs) > CAP_MS for runs in TRIES):
                    say(f"slow {label}: over {CAP_MS} ms at the cap")
                took = time.perf_counter() - start
                if took > CASE_S:
                    say(f"slow {label}: the case took {took:.1f} s")
    say("done")


def test_every_deny_pattern_stays_linear_on_adversarial_repeats():
    child = subprocess.Popen(
        [sys.executable, __file__],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    lines: queue.Queue = queue.Queue()

    def read() -> None:
        with child.stdout:
            for line in child.stdout:
                lines.put(line)
        lines.put(None)  # end of output: the child exited

    threading.Thread(target=read, daemon=True).start()
    slow, other, current, ready, finished = [], [], "start", False, False
    try:
        while not finished:
            try:
                line = lines.get(timeout=STALL_S if ready else STARTUP_S)
            except queue.Empty:
                wait = f"no answer in {STALL_S:.0f} s (exponential)" if ready else f"not ready in {STARTUP_S:.0f} s"
                slow.append(f"{current}: {wait}")
                break
            if line is None:
                break
            line = line.rstrip("\n")
            if line == "ready":
                ready = True
            elif line.startswith("case "):
                current = line[5:]
            elif line.startswith("slow "):
                slow.append(line[5:])
            elif line == "done":
                finished = True
            else:
                other.append(line)
    finally:
        child.kill()
        child.wait()
    output = "\n".join(other[-30:])
    assert finished or slow, f"the sweep stopped at {current} (exit {child.returncode}):\n{output}"
    assert not slow, "\n".join(slow)


def test_file_checks_scale_to_a_full_accumulated_line():
    for prefix, unit in [
        ("rm -", "r"),
        ("rm -", "f"),
        ("chown -", "r"),
        ("chmod ", "-R "),
        ("find / ", "item "),
        ("curl ", "sh $("),
        ("wget ", "python3 <("),
        ("", "curl -o item x; "),
        ("", "base64 "),
        ("base64 ", "-D "),
        ("curl ", ">"),
        ("", ".ssh/id_fixture.pub "),
        ("", "openssl enc "),
        ("", "xxd -e "),
    ]:
        short, full = (_whole(prefix, unit, n) + "5" for n in (g.TYPED_LINE_CAP // 2, g.TYPED_LINE_CAP))
        assert not _grows(g.dangerous_text, short, full), (prefix, unit)
        assert _ms(g.dangerous_text, full) < CAP_MS, (prefix, unit)


if __name__ == "__main__":
    _sweep(lambda line: print(line, flush=True))
