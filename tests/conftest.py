"""Repo-wide test switches. Workstream conftests may add their own, stricter rules."""

import os

import pytest


def pytest_collection_modifyitems(config, items):
    run_network = os.environ.get("VOCENNA_NETWORK_TESTS") == "1"
    skip_network = pytest.mark.skip(reason="needs network/API keys: set VOCENNA_NETWORK_TESTS=1")
    for item in items:
        if "network" in item.keywords and not run_network:
            item.add_marker(skip_network)


@pytest.fixture(autouse=True)
def _restore_environ():
    """The CLI copies config into os.environ; keep one test's settings out of the next."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)
