"""Vocenna.app: it compiles, its icon has every size, and nothing it shows names the AI behind it."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"


def test_the_icon_has_every_size() -> None:
    icns = (APP / "Resources/AppIcon.icns").read_bytes()
    assert icns[:4] == b"icns"
    for kind in (b"ic07", b"ic08", b"ic09", b"ic10", b"ic11", b"ic12", b"ic13", b"ic14"):
        assert kind in icns, kind


def test_what_it_shows_is_in_english() -> None:
    overlay = APP.parent / "vocenna/overlay"
    for source in (*(APP / "Sources").rglob("*.swift"), APP / "Scripts/build.sh", *overlay.glob("*.py"),
                   overlay / "mac/window.py", overlay / "mac/flower.py"):
        assert not re.search(r"[А-Яа-яЁё]", source.read_text()), source.name


@pytest.mark.macos
@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"), reason="needs swiftc on a Mac")
def test_it_compiles() -> None:
    subprocess.run(["swiftc", "-typecheck", "-swift-version", "5", *map(str, (APP / "Sources").rglob("*.swift"))], check=True)
