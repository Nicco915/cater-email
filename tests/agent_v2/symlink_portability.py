"""Opt-in symlink creation for tests that must not fail on WinError 1314.

Tests opt in to this helper through the portable_symlink fixture. On Windows without the symlink
privilege, directory links fall back to a junction and file links skip the
test with the privilege error named. Other operating systems re-raise
unexpected errors.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


def is_symlink_privilege_error(exc: BaseException) -> bool:
    """Recognize the Windows error for a missing symlink privilege."""
    return isinstance(exc, OSError) and getattr(exc, "winerror", None) == 1314


def _create_junction(link: Path, target: Path) -> None:
    if os.name != "nt":
        raise OSError("junctions are Windows-only")
    link.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, CATER_TEST_JUNCTION_LINK=str(link), CATER_TEST_JUNCTION_TARGET=str(target))
    completed = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference = 'Stop'; "
            "New-Item -ItemType Junction -Path $env:CATER_TEST_JUNCTION_LINK "
            "-Target $env:CATER_TEST_JUNCTION_TARGET | Out-Null",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if completed.returncode != 0 or not link.exists():
        detail = (completed.stderr or completed.stdout or "junction creation failed").strip()
        raise OSError(detail)


def symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False) -> str:
    """Create ``link``. Return ``symlink`` or ``junction``.

    File links skip the calling test when Windows refuses the privilege.
    Directory links on Windows use a junction instead, which does not need
    Developer Mode.
    """
    link = Path(link)
    target = Path(target)
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if not is_symlink_privilege_error(exc):
            raise
        if target_is_directory and os.name == "nt":
            _create_junction(link, target)
            return "junction"
        pytest.skip(f"symlink privilege unavailable (WinError 1314): {exc}")
    return "symlink"
