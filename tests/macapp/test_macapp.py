"""TezDive.app's logic: keys, setup steps, shortcut, and memory.json shared with the Python core."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tezdive.brain import Memory

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app/macos"


def test_app_resources_match_the_design() -> None:
    """The v3 look (docs/design/overlay-v3.md 0.6): the Coral Pair icon at every size; no bicycle, no font.

    The menu-bar glyph is drawn in code (Theme.swift) and checked against menubar-pair.svg in main.swift."""
    assert not (APP / "Resources/fonts").exists()
    assert not (APP / "Resources/icons").exists()
    icns = (APP / "Resources/AppIcon.icns").read_bytes()
    assert icns[:4] == b"icns"
    for kind in (b"ic04", b"ic05", b"ic07", b"ic08", b"ic09", b"ic10", b"ic11", b"ic12", b"ic13", b"ic14"):
        assert kind in icns, kind  # 16 to 512 points, at 1x and 2x
    sources = "".join(p.read_text() for p in (APP / "Sources").glob("*.swift"))
    for gone in ("Atkinson", "Bicycle", "BikePart", "voice(", "yellow"):
        assert gone not in sources, gone


@pytest.mark.macos
@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"), reason="needs swiftc on a Mac")
def test_app_logic_and_memory_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "memory.json"
    memory = Memory(path)
    memory.remember("Always use Chrome")
    memory.remember("flat white", "usual", "Coffee", "coffee order")
    memory.remember("list view first", "tip", "Finder")

    sources = [str(p) for p in (APP / "Sources").glob("*.swift") if p.name != "main.swift"]
    exe = tmp_path / "macapp"
    subprocess.run(["swiftc", "-swift-version", "5", "-o", str(exe), str(Path(__file__).with_name("main.swift")), *sources],
                   check=True)
    run = subprocess.run([str(exe), str(path)], capture_output=True, text=True, timeout=60, check=False)
    assert run.returncode == 0, run.stdout + run.stderr

    left = Memory(path)  # the app forgot the usual; Python still reads the rest, fields intact
    assert [(i.id, i.kind, i.text, i.subject) for i in left.items] == [
        ("m1", "fact", "Always use Chrome", ""), ("m3", "tip", "list view first", "Finder")]
    assert left.items[0].created > 0 and path.stat().st_mode & 0o777 == 0o600
    assert "about" in json.loads(path.read_text())
