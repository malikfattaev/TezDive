"""Fixtures for the pointer tests. The fake server lives in fake_dexter.py."""

from __future__ import annotations

import pytest
from fake_dexter import FakeDexterServer


@pytest.fixture
async def dexter_server():
    server = FakeDexterServer()
    await server.start()
    yield server
    await server.stop()
    assert server.errors == [], f"client broke the protocol: {server.errors!r}"
