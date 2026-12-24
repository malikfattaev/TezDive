"""Words arriving as a streaming recogniser would report them, with no sound at all."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from tezdive.core.events import EventBus, SpeechFinal, SpeechPartial


async def speak_text(
    bus: EventBus, text: str, utterance_id: int = 1, *, final: str | None = None, pace: float = 1.0,
    word_s: float = 0.36, heard_s: float = 0.25, settle_s: float = 0.45, endpoint_s: float = 1.0,
    on_word: Callable[[int, str], None] | None = None,
) -> None:
    """`text` as a streaming recogniser would report it, with no sound at all: each word
    `heard_s` after it was said, settled `settle_s` later, the end `endpoint_s` after the last
    word (which is a pause until then). `final`: the last version, when it differs. `pace` scales every time; `on_word(i, word)`
    is called as word i (from 1) is said."""
    loop = asyncio.get_running_loop()
    words, start, t = text.split(), loop.time(), 0.0
    said: list[float] = []
    for w in words:
        t += word_s
        said.append(t * pace)
        t += 0.25 if w[-1] in ",.;?!" else 0.0
    done, seen = 0, ("", "")
    while (now := loop.time() - start) < (t + endpoint_s) * pace:
        while done < len(words) and said[done] <= now:
            done += 1
            if on_word is not None:
                on_word(done, words[done - 1])
        heard = " ".join(w for w, at in zip(words, said, strict=True) if at + heard_s * pace <= now)
        firm = " ".join(w for w, at in zip(words, said, strict=True) if at + (heard_s + settle_s) * pace <= now)
        if heard and (heard, firm) != seen:
            seen = (heard, firm)
            bus.publish(SpeechPartial(heard, utterance_id, stable=firm, paused=firm == text))
        await asyncio.sleep(0.03 * pace)
    bus.publish(SpeechFinal(final or text, utterance_id))
