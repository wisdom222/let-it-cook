"""The CI gate's own checks (scripts/ci/gate.py)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GATE_PATH = ROOT / "scripts" / "ci" / "gate.py"

pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason="gate.py needs tomllib")


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("ci_gate", GATE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_python_dependency_is_pinned_exactly(gate, tmp_path):
    out = tmp_path / "pins.txt"
    assert gate.pins(out) == []
    lines = out.read_text().splitlines()
    assert lines and all("==" in line and ";" not in line for line in lines)


def test_leak_patterns(gate):
    home = "/" + "Users/" + "someone/project"
    assert gate.MACHINE_PATH.search(home)
    assert gate.MACHINE_PATH.search("/" + "home/" + "someone")
    assert not gate.MACHINE_PATH.search("/" + "Users/" + "Shared/x")
    mail = "someone" + "@" + "mail.test"
    assert gate.EMAIL.search(mail) and not gate.EMAIL_OK.search(mail)
    for ok in ("a" + "@" + "example.com", "1+a" + "@" + "users.noreply.github.com"):
        assert gate.EMAIL_OK.search(gate.EMAIL.search(ok).group(0))
    assert not gate.EMAIL.search("cargo-deny" + "@" + "0.22.1")  # a version, not an address


def test_conflict_markers_are_found(gate, tmp_path):
    ours, base, mid, theirs = "<" * 7, "|" * 7, "=" * 7, ">" * 7
    text = f"intro\n{ours} HEAD\nmine\n{base} base\nold\n{mid}\nyours\n{theirs} origin/main\nend\n"
    found = gate.conflict_problems(text, "docs/safety.md")
    assert [p.split(": ", 1)[0] for p in found] == ["docs/safety.md:2", "docs/safety.md:4", "docs/safety.md:8"]
    # A bare marker line with nothing after it counts too.
    assert gate.conflict_problems(f"{ours}\nx\n{theirs}\n", "a.py") != []
    # Markdown headings, diff hunks in prose and arrows are not markers.
    clean = f"Title\n{mid}\n\n    {ours} indented in a code block\nx <<<<<<<< y\n{'>' * 8} eight\n-> and >> stay\n"
    assert gate.conflict_problems(clean, "README.md") == []


def test_the_repo_has_no_conflict_markers(gate):
    assert gate.conflicts() == []
