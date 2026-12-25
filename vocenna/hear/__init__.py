"""Hearing: voice detection and speech-to-text, streamed.

Pipeline: AudioSource (MicSource / ArraySource / WavFileSource) -> Vad (SileroVad live, EnergyVad in tests)
-> StreamingSpeech (endpointing, partial scheduling, windowing) -> Transcriber
(GigaamTranscriber; FakeTranscriber for tests) -> SpeechPartial / SpeechFinal on the EventBus.

Importing this package needs no optional dependency: numpy, sounddevice and onnxruntime are
imported only when used.
"""

from .audio import (
    ArraySource,
    AudioFrame,
    AudioSource,
    MicSource,
    WavFileSource,
    read_wav,
    rms_dbfs,
    to_pcm16,
    write_wav,
)
from .stream import SpeechConfig, StreamingSpeech, UtteranceStats
from .transcribe import (
    FakeTranscriber,
    GigaamTranscriber,
    Transcriber,
    clean_text,
)
from .vad import EnergyVad, SileroVad, SmoothedVad, Vad

__all__ = [
    "ArraySource",
    "AudioFrame",
    "AudioSource",
    "EnergyVad",
    "FakeTranscriber",
    "GigaamTranscriber",
    "MicSource",
    "SileroVad",
    "SmoothedVad",
    "SpeechConfig",
    "StreamingSpeech",
    "Transcriber",
    "UtteranceStats",
    "Vad",
    "WavFileSource",
    "clean_text",
    "read_wav",
    "rms_dbfs",
    "to_pcm16",
    "write_wav",
]
