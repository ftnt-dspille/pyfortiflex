"""Shared pytest fixtures for the offline tests."""

from __future__ import annotations

import pytest
from fakes import FakeFortiFlex


@pytest.fixture
def flex_factory():
    """The in-memory FortiFlex class (build an instance per test with its arguments)."""
    return FakeFortiFlex
