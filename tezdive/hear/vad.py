"""Voice activity detection: per-frame speech / not-speech.

  EnergyVad  needs no model. Frame RMS in dBFS against an adaptive noise floor,
             with hysteresis (higher threshold to start, lower to stay), an onset
             requirement (N consecutive loud frames) and a hangover (stay "speech" for
             `hangover_ms` after the level drops, to bridge gaps between words).
  SileroVad  a small model that knows a voice from other sounds; what live mode uses.

All VADs share the onset/hangover smoothing in `SmoothedVad` and report
`last_voiced_end_ms`: the end of the last frame that really had voice (before hangover),
which the streamer uses as the speech-end time.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from .audio import AudioFrame, pcm_samples, rms_dbfs


class Vad(ABC):
    hangover_ms: float = 0.0
    # end time (now_ms scale) of the last frame with actual voice, if the VAD knows it
    last_voiced_end_ms: float | None = None

    @abstractmethod
    def is_speech(self, frame: AudioFrame) -> bool:
        """Smoothed decision for this frame (True during speech and its hangover)."""

    def reset(self) -> None:
        self.last_voiced_end_ms = None


class SmoothedVad(Vad):
    """Turns a raw per-frame classifier into a stable decision: `onset_frames`
    consecutive voiced frames to switch on, `hangover_ms` of unvoiced frames to switch off."""

    def __init__(self, *, onset_frames: int = 2, hangover_ms: float = 120.0) -> None:
        self.onset_frames = max(1, onset_frames)
        self.hangover_ms = hangover_ms
        self.active = False
        self._run = 0
        self._since_voiced = 0.0
        self.last_voiced_end_ms = None

    @abstractmethod
    def _voiced(self, frame: AudioFrame) -> bool:
        """Raw decision for one frame."""

    def is_speech(self, frame: AudioFrame) -> bool:
        if self._voiced(frame):
            self._run += 1
            self._since_voiced = 0.0
            self.last_voiced_end_ms = frame.end_ms
            if self._run >= self.onset_frames:
                self.active = True
        else:
            self._run = 0
            if self.active:
                self._since_voiced += frame.duration_ms
                if self._since_voiced > self.hangover_ms:
                    self.active = False
        return self.active

    def reset(self) -> None:
        self.active = False
        self._run = 0
        self._since_voiced = 0.0
        self.last_voiced_end_ms = None


class EnergyVad(SmoothedVad):
    """Energy VAD with an adaptive noise floor.

    The floor starts as the quietest frame seen during the first `calibration_ms`, then
    follows the level: quickly downwards (alpha_down), moderately upwards while not in
    speech (alpha_up), and very slowly upwards during speech (alpha_speech), so a
    permanent rise in background noise (a fan turning on) is absorbed in seconds instead
    of being taken as never-ending speech.

    Voiced if level > floor + start_margin_db (or floor + stay_margin_db while active),
    and always above `min_db` so near-silence never counts however low the floor gets.
    """

    def __init__(
        self,
        *,
        start_margin_db: float = 12.0,
        stay_margin_db: float = 7.0,
        min_db: float = -55.0,
        calibration_ms: float = 150.0,
        alpha_down: float = 0.2,
        alpha_up: float = 0.05,
        alpha_speech: float = 0.005,
        onset_frames: int = 2,
        hangover_ms: float = 120.0,
    ) -> None:
        super().__init__(onset_frames=onset_frames, hangover_ms=hangover_ms)
        self.start_margin_db = start_margin_db
        self.stay_margin_db = stay_margin_db
        self.min_db = min_db
        self.calibration_ms = calibration_ms
        self.alpha_down = alpha_down
        self.alpha_up = alpha_up
        self.alpha_speech = alpha_speech
        self.floor_db: float | None = None
        self.level_db = -100.0
        self._calibrated_ms = 0.0

    def _voiced(self, frame: AudioFrame) -> bool:
        e = rms_dbfs(frame.pcm)
        self.level_db = e
        if self.floor_db is None or self._calibrated_ms < self.calibration_ms:
            self.floor_db = e if self.floor_db is None else min(self.floor_db, e)
            self._calibrated_ms += frame.duration_ms
            return False
        margin = self.stay_margin_db if self.active else self.start_margin_db
        voiced = e > max(self.floor_db + margin, self.min_db)
        if e < self.floor_db:
            self.floor_db += self.alpha_down * (e - self.floor_db)
        elif self.active or voiced:
            self.floor_db += self.alpha_speech * (e - self.floor_db)
        else:
            self.floor_db += self.alpha_up * (e - self.floor_db)
        return voiced

    def reset(self) -> None:
        super().reset()
        self.floor_db = None
        self._calibrated_ms = 0.0


class SileroVad(SmoothedVad):
    """Silero VAD v5 on ONNX Runtime: tells a voice from typing, music and fans, which loudness
    cannot. It takes windows of 512 samples (32 ms at 16 kHz) with the last 64 of the window before,
    so frames are buffered and each uses the newest probability. About 0.1 ms per window."""

    WINDOW, CONTEXT = 512, 64

    def __init__(self, threshold: float = 0.5, *, onset_frames: int = 1, hangover_ms: float = 120.0) -> None:
        super().__init__(onset_frames=onset_frames, hangover_ms=hangover_ms)
        self.threshold = threshold
        self._model: Any = None
        self._forget()

    def _forget(self) -> None:
        self._buf: list[int] = []
        self._prob = 0.0
        self._state: Any = None
        self._context: Any = None

    def _load(self) -> Any:
        from onnxruntime import InferenceSession, SessionOptions

        from .models import VOICE, folder

        options = SessionOptions()
        options.intra_op_num_threads = 1
        found = folder(VOICE)
        assert found is not None
        return InferenceSession(str(found / "onnx/model.onnx"), options, providers=["CPUExecutionProvider"])

    def warm(self) -> None:
        self._model = self._model or self._load()

    def _voiced(self, frame: AudioFrame) -> bool:
        import numpy as np

        if self._model is None:
            self._model = self._load()
        if self._state is None:
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
            self._context = np.zeros((1, self.CONTEXT), dtype=np.float32)
        self._buf.extend(pcm_samples(frame.pcm))
        while len(self._buf) >= self.WINDOW:
            window = np.asarray([self._buf[: self.WINDOW]], dtype=np.float32) / 32768.0
            del self._buf[: self.WINDOW]
            heard, self._state = self._model.run(["output", "stateN"], {
                "input": np.concatenate((self._context, window), axis=1), "state": self._state,
                "sr": np.array(frame.sample_rate, dtype=np.int64)})
            self._context = window[:, -self.CONTEXT:]
            self._prob = float(heard.reshape(-1)[0])
        return self._prob >= self.threshold

    def reset(self) -> None:
        super().reset()
        self._forget()
