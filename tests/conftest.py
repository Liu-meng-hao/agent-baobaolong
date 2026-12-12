"""pytest 全局夹具。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def settings():
    from core.config import get_settings

    return get_settings()


@pytest.fixture()
def clock():
    from core.clock import build_clock

    return build_clock("2026-09-16T08:30:00+08:00")
