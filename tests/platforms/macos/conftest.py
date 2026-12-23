"""Skip @pytest.mark.macos tests unless running on a Mac with `-m macos` (or TEZDIVE_MACOS_LIVE=1).

They drive the real UI (TextEdit) and need Accessibility + Screen Recording permission, so
they never run by default, not even on the macOS CI runner.
"""

import os
import sys

import pytest


def pytest_collection_modifyitems(config, items):
    on_mac = sys.platform == "darwin"
    asked = "macos" in (config.getoption("-m") or "") or os.environ.get("TEZDIVE_MACOS_LIVE") == "1"
    reason = ("needs a real macOS session: run `pytest -m macos tests/platforms/macos` on a Mac"
              if not on_mac else "live macOS UI test: run with -m macos or TEZDIVE_MACOS_LIVE=1")
    for item in items:
        if item.get_closest_marker("macos") is not None and not (on_mac and asked):
            item.add_marker(pytest.mark.skip(reason=reason))
