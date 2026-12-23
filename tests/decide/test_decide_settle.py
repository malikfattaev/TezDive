import asyncio

from tezdive.core.types import AXSnapshot, Frame, now_ms
from tezdive.decide.runner import freeze
from tezdive.decide.settle import NoSettler, Settler
from tezdive.platforms.fake import FakePlatform


class SlowApp(FakePlatform):
    """The title changes `react_ms` after `poke()`, then changes `extra` more times, one per read."""

    def __init__(self, react_ms: float = 0.0, extra: int = 0) -> None:
        super().__init__()
        self.react_at: float | None = None
        self.react_ms = react_ms
        self.extra = extra
        self.reads = 0

    def poke(self) -> None:
        self.react_at = now_ms() + self.react_ms

    async def read_tree(self, max_elements: int = 400) -> AXSnapshot:
        self.reads += 1
        if self.react_at is not None and now_ms() >= self.react_at:
            if self.extra > 0:
                self.extra -= 1
                self.elements["e2"].value += "."
            elif not self.elements["e2"].value:
                self.elements["e2"].value = "loaded"
        return freeze(await super().read_tree(max_elements))


async def test_settles_after_two_equal_reads():
    app = SlowApp(extra=3)
    before = await app.read_tree()
    app.poke()
    res = await Settler(poll_ms=2, min_wait_unchanged_ms=0).settle(app, before)
    assert res.stable and res.changed and res.snapshot.elements["e2"].value == "..."
    assert res.waited_ms < 100


async def test_waits_for_a_late_reaction_instead_of_settling_early():
    app = SlowApp(react_ms=60)
    before = await app.read_tree()
    app.poke()
    res = await Settler(poll_ms=5, min_wait_unchanged_ms=100).settle(app, before)
    assert res.changed and res.snapshot.elements["e2"].value == "loaded"
    assert 55 <= res.waited_ms < 300


async def test_no_change_settles_after_min_wait():
    app = SlowApp()
    before = await app.read_tree()
    res = await Settler(poll_ms=5, min_wait_unchanged_ms=40).settle(app, before)
    assert res.stable and not res.changed and 35 <= res.waited_ms < 200


async def test_timeout_when_never_stable():
    app = SlowApp(extra=10_000)
    app.poke()
    res = await Settler(poll_ms=2, timeout_ms=50).settle(app, None)
    assert not res.stable and 50 <= res.waited_ms < 150


async def test_frames_must_be_quiet_too():
    class Flicker(SlowApp):
        def __init__(self):
            super().__init__()
            self.frames = 5

        async def capture_frame(self, max_width=1280, min_change=0.002):
            self.frames -= 1
            return Frame(now_ms(), 1, 1, b"") if self.frames > 0 else None

    app = Flicker()
    res = await Settler(poll_ms=1, min_wait_unchanged_ms=0, use_frames=True).settle(app, None)
    assert res.stable and app.frames <= 0


async def test_no_settler_reads_once():
    app = SlowApp()
    res = await NoSettler().settle(app, None)
    assert res.reads == 1 and app.reads == 1
    await asyncio.sleep(0)
