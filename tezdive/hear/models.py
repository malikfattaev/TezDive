"""The models TezDive listens and speaks with. They run on this Mac: GigaAM v3 turns Russian speech
into text, Silero says whether anybody is speaking (both MIT), Supertonic 3 reads answers aloud
(OpenRAIL-M). Fetched once, at a fixed revision, into the usual Hugging Face cache; after that no
network is used."""

from __future__ import annotations

from pathlib import Path
from typing import Any

SPEECH = ("istupakov/gigaam-v3-onnx", "7f6d12bba540bd0b3bb1c198ad18d7e5b0f043c2",
          ("config.json", "v3_e2e_rnnt_*.int8.onnx", "v3_e2e_rnnt_vocab.txt"))
VOICE = ("onnx-community/silero-vad", "e71cae966052b992a7eca6b17738916ce0eca4ec", ("onnx/model.onnx",))
SAYING = ("Supertone/supertonic-3", "3cadd1ee6394adea1bd021217a0e650ede09a323",
          ("onnx/tts.json", "onnx/unicode_indexer.json", "onnx/duration_predictor.onnx", "onnx/text_encoder.onnx",
           "onnx/vector_estimator.onnx", "onnx/vocoder.onnx", "voice_styles/M1.json"))
Model = tuple[str, str, tuple[str, ...]]


def folder(model: Model, *, download: bool = True) -> Path | None:
    """Where the files of `model` are; None when they are not here and `download` is off."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    repo, revision, files = model
    try:
        found = Path(snapshot_download(repo, revision=revision, allow_patterns=list(files), local_files_only=True))
        if all(any(found.glob(pattern)) for pattern in files):
            return found
    except LocalEntryNotFoundError:
        pass
    if not download:
        return None
    return Path(snapshot_download(repo, revision=revision, allow_patterns=list(files)))


def ready() -> bool:
    return all(folder(m, download=False) is not None for m in (SPEECH, VOICE))


def session_options(threads: int) -> Any:
    """For a model that runs a moment, many times a second: its threads sleep in between. By default
    they wait for the next run in a busy loop, which costs as much processor time as the work."""
    from onnxruntime import SessionOptions

    options = SessionOptions()
    options.intra_op_num_threads = threads
    for pool in ("intra_op", "inter_op"):
        options.add_session_config_entry(f"session.{pool}.allow_spinning", "0")
    return options
