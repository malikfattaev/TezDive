"""Soniox client logic against a fake WebSocket: no network, key or microphone."""

import asyncio
import json

from tezdive.core.events import EventBus, SpeechFinal, SpeechPartial
from tezdive.hear.audio import AudioFrame, AudioSource
from tezdive.hear.soniox import SonioxError, SonioxSpeech, Utterance, build_config


def tok(text, final=True, end=None):
    t = {"text": text, "is_final": final}
    if end is not None:
        t["end_ms"] = end
    return t


def test_config_shape():
    c = build_config(sample_rate=16000, language_hints=["en", "en", "hi"], terms=["Gmail", "", "Gmail", "Slack"])
    assert c["model"] == "stt-rt-v6" and c["audio_format"] == "pcm_s16le"
    assert (c["sample_rate"], c["num_channels"]) == (16000, 1)
    assert c["language_hints"] == ["en", "hi"] and c["enable_endpoint_detection"] is True
    assert c["context"]["terms"] == ["Gmail", "Slack"]
    assert "api_key" not in c  # the key travels in the Authorization header
    assert "context" not in build_config(sample_rate=16000, language_hints=[], terms=[])


def test_utterance_final_tokens_append_and_the_tail_is_replaced():
    u = Utterance()
    assert not u.feed([tok("Open", end=300), tok(" ", end=310), tok("Chro", final=False), tok("me", final=False)])
    assert (u.final, u.text) == ("Open ", "Open Chrome")
    assert not u.feed([tok("Chrome", end=700), tok(" and", final=False)])
    assert (u.final, u.text, u.last_end_ms) == ("Open Chrome", "Open Chrome and", 700.0)
    assert u.feed([tok(" and", end=900), tok(" then", end=1100), tok("<end>")])
    assert u.final == "Open Chrome and then" and u.text == "Open Chrome and then"


class FakeWS:
    def __init__(self, responses):
        self.sent, self.closed = [], False
        self._q = asyncio.Queue()
        for r in responses:
            self._q.put_nowait(json.dumps(r))

    async def send(self, data):
        self.sent.append(data)

    async def close(self):
        self.closed = True

    def __aiter__(self):
        return self

    async def __anext__(self):
        while not any(isinstance(m, bytes) for m in self.sent):
            await asyncio.sleep(0.001)  # a real server answers only after it has audio
        item = await self._q.get()
        if item is None:
            raise StopAsyncIteration
        return item

    def end(self):
        self._q.put_nowait(None)


class Mic(AudioSource):
    sample_rate = 16000

    async def frames(self):
        t = 1000.0
        while True:
            yield AudioFrame(b"\x01\x00" * 480, t)
            t += 30.0
            await asyncio.sleep(0.001)


async def run_with(responses):
    bus = EventBus()
    q = bus.subscribe(SpeechPartial, SpeechFinal)
    ws = FakeWS(responses)

    async def connect(url):
        return ws

    speech = SonioxSpeech(Mic(), bus, api_key="k", connect=connect, terms=["Gmail"])
    task = asyncio.create_task(speech.run())
    await asyncio.sleep(0.05)
    ws.end()
    result = await asyncio.gather(task, return_exceptions=True)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    return ws, events, result[0]


async def test_stream_publishes_partials_with_the_stable_part_then_the_final():
    ws, events, _ = await run_with([
        {"tokens": [tok("Open", end=300), tok(" Chro", final=False)]},
        {"tokens": [tok(" Chrome", end=700), tok(" and", final=False)]},
        {"tokens": [tok(" and", end=900), tok(" then", end=1000), tok(" open", end=1300), tok(" Gmail", end=1800)]},
        {"tokens": [tok("<end>")]},
        {"tokens": [tok("Stop", end=2500), tok("<end>")]},
    ])
    partials = [e for e in events if isinstance(e, SpeechPartial)]
    finals = [e for e in events if isinstance(e, SpeechFinal)]
    assert [(p.text, p.stable) for p in partials] == [
        ("Open Chro", "Open"), ("Open Chrome and", "Open Chrome"),
        ("Open Chrome and then open Gmail", "Open Chrome and then open Gmail"),
    ]
    assert [(f.text, f.utterance_id) for f in finals] == [("Open Chrome and then open Gmail", 0), ("Stop", 1)]
    assert finals[0].speech_end_ms == 1000.0 + 1800.0  # first sample's time + the last word's end
    config = json.loads(ws.sent[0])
    assert config["model"] == "stt-rt-v6" and config["context"]["terms"] == ["Gmail"]
    assert any(isinstance(m, bytes) and len(m) >= 960 * 3 for m in ws.sent)  # audio in ~90 ms messages
    assert ws.sent[-1] == "" and ws.closed  # end of audio, then close


async def test_error_response_raises():
    _ws, _events, result = await run_with([
        {"tokens": [], "error_code": 401, "error_type": "unauthenticated", "error_message": "bad key"}])
    assert isinstance(result, SonioxError) and "unauthenticated" in str(result)


async def test_missing_key_is_reported():
    speech = SonioxSpeech(Mic(), EventBus(), api_key="")
    speech.api_key = ""
    try:
        await speech.run()
    except SonioxError as e:
        assert "SONIOX_API_KEY" in str(e)
    else:
        raise AssertionError("expected SonioxError")


def test_common_word_prefix_never_ends_inside_a_word():
    from tezdive.hear.soniox import common_word_prefix as cwp

    assert cwp("open Chrome and th", "open Chrome and then go") == "open Chrome and"
    assert cwp("open Chro", "open Chrome") == "open"
    assert cwp("open Chrome", "open Chrome") == "open Chrome"
    assert cwp("open Chrome and", "open Crumb and") == "open"
    assert cwp("", "open") == ""


def test_words_that_stop_changing_become_actionable_before_the_service_finalises_them():
    u = Utterance(settle_ms=450)
    u.feed([tok("open Chrome", final=False)])
    assert u.stable(1000.0) == ""  # just heard: could still change
    u.feed([tok("open Chrome and then", final=False)])
    assert u.stable(1300.0) == ""
    u.feed([tok("open Chrome and then go to", final=False)])
    assert u.stable(1500.0) == "open Chrome"  # unchanged since 1000: half a second
    u.feed([tok("open Chrome and then go to YouTube", final=False)])
    assert u.stable(1800.0) == "open Chrome and then"
    # the service's own finality wins once it is longer
    u.feed([tok("open Chrome and then go to YouTube and play", final=True)])
    assert u.stable(1810.0) == "open Chrome and then go to YouTube and play"


def test_a_guess_that_changes_is_not_treated_as_settled():
    u = Utterance(settle_ms=450)
    u.feed([tok("open crumb", final=False)])
    u.stable(1000.0)
    u.feed([tok("open Chrome and", final=False)])
    assert u.stable(1500.0) == "open"  # "crumb" changed, so only "open" has held


async def test_speech_in_another_language_is_dropped():
    # First real run: a Tamil song from the laptop's speakers was taken for the user's commands.
    def lang(text, code, final=True, end=None):
        t = tok(text, final, end)
        t["language"] = code
        return t

    _ws, events, _ = await run_with([
        {"tokens": [lang("என்", "ta", end=300), lang(" பாட்டா", "ta", final=False)]},
        {"tokens": [lang(" பாட்டா", "ta", end=800), lang(" மாதிரி", "ta", end=1200), tok("<end>")]},
        {"tokens": [lang("Open", "en", end=2000), lang(" Slack", "en", end=2400), tok("<end>")]},
    ])
    assert [e.text for e in events if isinstance(e, SpeechFinal)] == ["Open Slack"]
    assert all("Open" in e.text for e in events if isinstance(e, SpeechPartial))


def test_a_few_foreign_words_inside_the_users_sentence_are_kept():
    u = Utterance()
    u.feed([{"text": "play", "is_final": True, "language": "en"}, {"text": " Aditya", "is_final": True, "language": "ta"},
            {"text": " music", "is_final": True, "language": "en"}])
    assert not u.foreign({"en"})
    assert not Utterance().foreign({"en"})  # nothing heard yet



async def test_settled_words_are_announced_during_a_pause_with_no_new_messages():
    bus = EventBus()
    q = bus.subscribe(SpeechPartial)
    ws = FakeWS([{"tokens": [tok("Open Gmail", final=False)]}])

    async def connect(url):
        return ws

    speech = SonioxSpeech(Mic(), bus, api_key="k", connect=connect, tick_s=0.05)
    task = asyncio.create_task(speech.run())
    await asyncio.sleep(0.7)  # the service sends nothing more; half a second passes
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert events[0].stable == ""  # just heard
    assert events[-1].text == "Open Gmail" and events[-1].stable == "Open Gmail"  # settled by time alone


async def test_stream_reopens_with_fresh_hint_words_when_quiet_and_the_screen_changed():
    bus = EventBus()
    sockets = []
    offered = [["Ana", "Report"], ["Ana", "Report"], ["Budget", "Lena", "Invoices", "Clients"]]

    async def connect(url):
        ws = FakeWS([])
        sockets.append(ws)
        return ws

    async def more_terms():
        return offered[min(more_terms.calls, len(offered) - 1)]

    async def counted():
        out = await more_terms()
        more_terms.calls += 1
        return out

    more_terms.calls = 0
    speech = SonioxSpeech(Mic(), bus, api_key="k", connect=connect, tick_s=0.02, more_terms=counted,
                          refresh_idle_s=0.05, terms=["Gmail"])
    task = asyncio.create_task(speech.run())
    # the 4 s minimum connection age is for real use; shorten it by back-dating the connection
    for _ in range(200):
        await asyncio.sleep(0.01)
        speech._connected_ms -= 5000
        if len(sockets) >= 2:
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(sockets) >= 2 and speech.reconnects >= 1
    first, second = json.loads(sockets[0].sent[0]), json.loads(sockets[1].sent[0])
    assert first["context"]["terms"][:3] == ["Ana", "Report", "Gmail"]
    assert second["context"]["terms"][:4] == ["Budget", "Lena", "Invoices", "Clients"]
    assert sockets[0].closed  # the old stream was ended properly


def test_names_in_a_window_and_the_vocabulary_file(tmp_path, monkeypatch):
    from tezdive.core.types import AXSnapshot, UIElement
    from tezdive.live import run

    els = {
        "e1": UIElement("e1", "button", "Sam"),
        "e2": UIElement("e2", "row", "Lena Brooks"),
        "e3": UIElement("e3", "text", "this is a long sentence of ordinary words that nobody would say"),
        "e4": UIElement("e4", "group", "Toolbar"),
        "e5": UIElement("e5", "link", "quarterly report.pdf"),
        "e6": UIElement("e6", "button", "Sam"),
        "e7": UIElement("e7", "other", "Kovalevskaya papers"),  # a Finder icon
    }
    assert run.names_in(AXSnapshot("Google Chrome", "x", els)) == [
        "Google Chrome", "Sam", "Lena Brooks", "Kovalevskaya papers"]
    vocab = tmp_path / "vocabulary.txt"
    vocab.write_text("# my words\nSam Lee\n\nLumenfold\n")
    monkeypatch.setattr(run, "VOCABULARY", vocab)
    assert run.vocabulary() == ["Sam Lee", "Lumenfold"]
