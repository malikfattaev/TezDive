"""Name tags follow faces by position. No Mac needed: the faces are scripted."""

import asyncio

from vocenna.core.events import Drawing, EventBus
from vocenna.core.types import Rect
from vocenna.decide.follow import FaceFollower, match_faces


def test_faces_are_matched_to_the_nearest_one_and_each_only_once():
    tracked = {"face1": Rect(100, 100, 60, 60), "face2": Rect(400, 100, 60, 60)}
    # both moved a little, and the detector returned them in the other order
    now = match_faces(tracked, [Rect(410, 110, 60, 60), Rect(92, 104, 60, 60)])
    assert (now["face1"].x, now["face2"].x) == (92, 410)
    # one person left: the other keeps their own tag, the missing one stays where it was
    now = match_faces(tracked, [Rect(405, 100, 60, 60)])
    assert (now["face1"].x, now["face2"].x) == (100, 405)
    # a face far from where anyone was is a new person, not a tracked one
    assert match_faces(tracked, [Rect(900, 500, 60, 60)]) == tracked


async def test_follower_publishes_a_move_for_each_drawing_whose_face_moved():
    class Camera:
        def __init__(self):
            self.frames = [[Rect(100, 100, 60, 60), Rect(400, 100, 60, 60)],
                           [Rect(130, 100, 60, 60), Rect(400, 100, 60, 60)]]

        async def find_faces(self):
            return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    bus = EventBus()
    moves = bus.subscribe(Drawing)
    follower = FaceFollower(Camera(), bus, interval_s=0.01)
    follower.set_faces({"face1": Rect(100, 100, 60, 60), "face2": Rect(400, 100, 60, 60)})
    follower.attach("d1", "face1")
    follower.attach("d2", "face2")
    ev = await asyncio.wait_for(moves.get(), 2)
    assert (ev.op, ev.id) == ("move", "d1")  # only the face that moved
    assert ev.bounds.x < 130 and ev.bounds.y < 100 and ev.bounds.h > 60  # the whole head, not just the face
    await follower.stop()
    assert moves.empty() and not follower.attached


async def test_a_tag_goes_away_when_the_camera_is_closed():
    class Closed:
        async def find_faces(self):
            return []

    bus = EventBus()
    out = bus.subscribe(Drawing)
    follower = FaceFollower(Closed(), bus, interval_s=0.001, gone_after=3)
    follower.set_faces({"face1": Rect(100, 100, 60, 60)})
    follower.items.put("d1", 'label "Sam"', "t1")
    follower.attach("d1", "face1")
    ev = await asyncio.wait_for(out.get(), 2)
    assert (ev.op, ev.id) == ("clear", "d1")
    assert not follower.attached and follower.items.describe() == ""
