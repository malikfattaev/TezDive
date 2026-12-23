"""Voice activity detection: per-frame speech / not-speech.

  EnergyVad  dependency-free default. Frame RMS in dBFS against an adaptive noise floor,
             with hysteresis (higher threshold to start, lower to stay), an onset
             requirement (N consecutive loud frames) and a hangover (stay "speech" for
             `hangover_ms` after the level drops, to bridge gaps between words).
  WebRtcVad  wrapper over `webrtcvad` (lazy import; 10/20/30 ms frames). Untested here.
  SileroVad  wrapper over Silero VAD (`silero-vad` package, ONNX; lazy import). Untested here.

All VADs share the onset/hangover smoothing in `SmoothedVad` and report
`last_voiced_end_ms`: the end of the last frame that really had voice (before hangover),
which the streamer uses as the speech-end time for the Gate 1 measurement.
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


class WebRtcVad(SmoothedVad):
    """Google WebRTC VAD (`pip install webrtcvad-wheels`). Frames must be 10, 20 or 30 ms
    at 8/16/32/48 kHz. aggressiveness 0 (lenient) .. 3 (strict). UNTESTED HERE."""

    def __init__(self, aggressiveness: int = 2, *, onset_frames: int = 2, hangover_ms: float = 120.0) -> None:
        super().__init__(onset_frames=onset_frames, hangover_ms=hangover_ms)
        self.aggressiveness = aggressiveness
        self._vad: Any = None

    def _voiced(self, frame: AudioFrame) -> bool:
        if self._vad is None:
            import webrtcvad

            self._vad = webrtcvad.Vad(self.aggressiveness)
        if round(frame.duration_ms) not in (10, 20, 30):
            raise ValueError(f"webrtcvad needs 10/20/30 ms frames, got {frame.duration_ms:.1f} ms")
        return bool(self._vad.is_speech(frame.pcm, frame.sample_rate))


class SileroVad(SmoothedVad):
    """Silero VAD v5 via the `silero-vad` package (ONNX runtime; `pip install silero-vad
    onnxruntime`). The model takes 512-sample windows at 16 kHz (32 ms), so frames are
    buffered and the latest window probability is used for each frame. More robust to
    noise and music than energy; costs ~0.1-0.5 ms per window on CPU. UNTESTED HERE."""

    WINDOW = 512

    def __init__(self, threshold: float = 0.5, *, onset_frames: int = 1, hangover_ms: float = 120.0) -> None:
        super().__init__(onset_frames=onset_frames, hangover_ms=hangover_ms)
        self.threshold = threshold
        self._model: Any = None
        self._buf: list[int] = []
        self._prob = 0.0

    def _voiced(self, frame: AudioFrame) -> bool:
        if self._model is None:
            from silero_vad import load_silero_vad

            self._model = load_silero_vad(onnx=True)
        import numpy as np
        import torch

        self._buf.extend(pcm_samples(frame.pcm))
        while len(self._buf) >= self.WINDOW:
            chunk = np.asarray(self._buf[: self.WINDOW], dtype=np.float32) / 32768.0
            del self._buf[: self.WINDOW]
            self._prob = float(self._model(torch.from_numpy(chunk), frame.sample_rate).item())
        return self._prob >= self.threshold

    def reset(self) -> None:
        super().reset()
        self._buf.clear()
        self._prob = 0.0
        if self._model is not None and hasattr(self._model, "reset_states"):
            self._model.reset_states()
