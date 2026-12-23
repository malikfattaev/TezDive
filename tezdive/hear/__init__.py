"""OS-08: streaming VAD + speech-to-text.

Pipeline: AudioSource (MicSource / ArraySource / WavFileSource) -> Vad (EnergyVad default)
-> StreamingSpeech (endpointing, partial scheduling, windowing) -> Transcriber
(WhisperCppTranscriber default, FasterWhisperTranscriber, FakeTranscriber for tests)
-> SpeechPartial / SpeechFinal on the EventBus.

Importing this package needs no optional dependency: numpy, sounddevice, pywhispercpp,
faster-whisper, webrtcvad and silero-vad are imported only when used.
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
    FasterWhisperTranscriber,
    Transcriber,
    WhisperCppTranscriber,
    clean_text,
)
from .vad import EnergyVad, SileroVad, SmoothedVad, Vad, WebRtcVad

__all__ = [
    "ArraySource",
    "AudioFrame",
    "AudioSource",
    "EnergyVad",
    "FakeTranscriber",
    "FasterWhisperTranscriber",
    "MicSource",
    "SileroVad",
    "SmoothedVad",
    "SpeechConfig",
    "StreamingSpeech",
    "Transcriber",
    "UtteranceStats",
    "Vad",
    "WavFileSource",
    "WebRtcVad",
    "WhisperCppTranscriber",
    "clean_text",
    "read_wav",
    "rms_dbfs",
    "to_pcm16",
    "write_wav",
]
