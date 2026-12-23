"""TezDive.app: it compiles, its icon has every size, and nothing it shows names the AI behind it."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app/macos"


def test_the_icon_has_every_size() -> None:
    icns = (APP / "Resources/AppIcon.icns").read_bytes()
    assert icns[:4] == b"icns"
    for kind in (b"ic07", b"ic08", b"ic09", b"ic10", b"ic11", b"ic12", b"ic13", b"ic14"):
        assert kind in icns, kind


def test_what_it_shows_is_in_russian() -> None:
    for source in (APP / "Sources").glob("*.swift"):
        for text in re.findall(r'(?:Text|Button|title:|withTitle:|return) ?\(?"([^"\\]*)"', source.read_text()):
            words = re.findall(r"[A-Za-z]{3,}", text.replace("TezDive", "").replace("API", ""))
            assert not words or re.fullmatch(r"[\w.]+", text), (source.name, text)  # (a symbol or a key name)


@pytest.mark.macos
@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"), reason="needs swiftc on a Mac")
def test_it_compiles() -> None:
    subprocess.run(["swiftc", "-typecheck", "-swift-version", "5", *map(str, (APP / "Sources").glob("*.swift"))], check=True)
