"""Opt-in fixtures for agent_v2 tests. Nothing here is autouse."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "agent_v2_symlink_portability",
    Path(__file__).with_name("symlink_portability.py"),
)
_MODULE = importlib.util.module_from_spec(_SPEC)
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(_MODULE)
symlink_or_skip = _MODULE.symlink_or_skip


@pytest.fixture
def portable_symlink():
    """Return ``symlink_or_skip`` for tests that opt in."""
    return symlink_or_skip
