"""The voice: Supertonic 3, a small neural network that runs on this Mac. A short answer takes it
about 0.4 s on an M4 (two threads: more are no faster)."""

from __future__ import annotations

import io
import logging
import threading
import wave
from typing import Any

from .words import is_russian

log = logging.getLogger(__name__)

NAME = "M1"
THREADS = 2
STEPS = 8  # fewer are faster, and rougher
SPEED = 1.05  # the model's own pace


class Voice:
    def __init__(self) -> None:
        self._engine: Any = None
        self._style: Any = None
        self._sounds: list[Any] = []  # what plays, and what has just ended: let go, it would lose its last moment
        self._playing = threading.Lock()

    @property
    def ready(self) -> bool:
        return self._engine is not None

    def load(self) -> None:
        """Fetches the model the first time (398 MB)."""
        from onnxruntime import InferenceSession
        from supertonic.core import Supertonic
        from supertonic.loader import load_configs, load_text_processor, load_voice_style_from_name

        from ..hear.models import SAYING, folder, session_options

        where = folder(SAYING)
        assert where is not None
        options = session_options(THREADS)
        parts = [InferenceSession(str(where / "onnx" / f"{part}.onnx"), options, providers=["CPUExecutionProvider"])
                 for part in ("duration_predictor", "text_encoder", "vector_estimator", "vocoder")]
        self._style = load_voice_style_from_name(where, NAME)
        engine = Supertonic(load_configs(where), load_text_processor(where), *parts)
        engine(["Да."], self._style, STEPS, SPEED, "ru")  # the first run is the slow one
        self._engine = engine

    def read(self, sentence: str) -> bytes:
        """The sentence as a WAV file."""
        import numpy as np

        _, unknown = self._engine.text_processor.validate_text(sentence)
        sentence = "".join(c for c in sentence if c not in unknown)
        sound, _ = self._engine([sentence], self._style, STEPS, SPEED, "ru" if is_russian(sentence) else "en")
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self._engine.sample_rate)
            w.writeframes((np.clip(sound.reshape(-1), -1, 1) * 32767).astype("<i2").tobytes())
        return out.getvalue()

    def play(self, sound: bytes) -> float:
        """Starts it, on the speakers chosen now, and says how many seconds it takes."""
        import objc
        from AppKit import NSSound
        from Foundation import NSData

        with self._playing, objc.autorelease_pool():
            playing = NSSound.alloc().initWithData_(NSData.dataWithBytes_length_(sound, len(sound)))
            playing.play()
            self._sounds = [*self._sounds[-1:], playing]
            return float(playing.duration())

    def stop(self) -> None:
        with self._playing:
            for sound in self._sounds:
                sound.stop()
            self._sounds = []
