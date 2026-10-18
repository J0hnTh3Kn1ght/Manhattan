"""
The shell launcher.

``scripts/manhattan-agent`` is normally reached through a symlink in
~/.local/bin, the way ai-start and ai-stop are, so it must resolve its own
path before deriving the project root.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = PROJECT_ROOT / "scripts" / "manhattan-agent"


requires_venv = pytest.mark.skipif(
    not (PROJECT_ROOT / ".venv" / "bin" / "python").exists(),
    reason="project virtualenv is not present",
)


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=60,
        cwd="/tmp",
    )


def test_launcher_is_valid_posix_shell():
    assert run(["sh", "-n", str(LAUNCHER)]).returncode == 0


@requires_venv
def test_launcher_runs_directly():
    result = run([str(LAUNCHER), "--help"])

    assert result.returncode == 0
    assert "Manhattan-AI local terminal agent" in result.stdout


@requires_venv
def test_launcher_runs_through_a_symlink(tmp_path):
    link = tmp_path / "manhattan-agent"
    link.symlink_to(LAUNCHER)

    result = run([str(link), "--help"])

    # A launcher that derived its root from the symlink's own directory
    # would fail to import the package at all.
    assert result.returncode == 0, result.stderr
    assert "Manhattan-AI local terminal agent" in result.stdout


@requires_venv
def test_launcher_does_not_need_an_activated_virtualenv(tmp_path):
    link = tmp_path / "manhattan-agent"
    link.symlink_to(LAUNCHER)

    result = subprocess.run(
        [str(link), "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        cwd="/tmp",
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
    )

    assert result.returncode == 0, result.stderr
