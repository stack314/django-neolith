"""Boots the host once for the test session."""

import pytest

from neolith import testing


@pytest.fixture(autouse=True, scope="session")
def _booted() -> None:
    """Boot the host before the first request, without reading a schema. This
    host has no database, so it would boot by itself as well; one that has a
    database needs this, since the test runner makes that database later.
    """
    testing.boot()
