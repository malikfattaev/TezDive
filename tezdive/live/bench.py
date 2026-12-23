"""Phase 0 measurements for live mode: is MiniCPM-o 4.5 live enough on this machine?

    python -m tezdive.live.bench --server .../build/bin/llama-omni-server \\
        --model ~/models/MiniCPM-o-4_5-gguf/MiniCPM-o-4_5-Q4_K_M.gguf --scenario ears

Speech is made with the Mac's own `say` command, so every run hears exactly the same audio and
needs no microphone. Scenarios:

  idle   silence only: the cost of one step, with and without a screen frame (U1)
  ears   spoken commands: does the model write `heard "..."` lines, how late, how exact (U2)
  eyes   screen frames while silent: does it write `see "..."` lines (U5)

Results print as a table and, with --out, append as JSON lines.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..hear.audio import SAMPLE_RATE, read_wav, write_wav
from ..hear.synth import silence
from .omni_http import OmniClient, OmniServer

STEP_MS = 1000
STEP_BYTES = SAMPLE_RATE * 2  # one second of 16-bit mono

# The model was trained with a system turn that starts with this sentence in two-way mode, so
# the instructions are added after it rather than replacing it.
DUPLEX_LEAD = "Streaming Duplex Conversation!"

EARS_PROMPT = (
    "You are the ears and eyes of a computer agent. You never chat and never answer questions. "
    "When the user finishes saying something, write exactly one line: heard \"<their words, "
    "word for word>\". When something important changes on the screen (a dialog or popup opens, "
    "a page finishes loading, an error appears, a video starts), write one line: see \"<what "
    "changed, under 12 words>\". Otherwise stay silent."
)

COMMANDS = [
    "open TextEdit and type hello from tezdive",
    "scroll down",
    "make a new folder called inbox",
    "stop",
    "go to wikipedia and search for Alan Turing",
    "what app is open right now",
    "actually make it about cricket",
    "close this window",
]


@dataclass
class Step:
    n: int
    label: str
    prefill_ms: float
    decode_ms: float
    text: str
    is_listen: bool
    first_token_ms: float | None = None
    frame: bool = False

    @property
    def total_ms(self) -> float:
        return self.prefill_ms + self.decode_ms


@dataclass
class Report:
    scenario: str
    use_tts: bool
    steps: list[Step] = field(default_factory=list)
    notes: dict[str, object] = field(default_factory=dict)


def say_to_pcm(text: str, workdir: str, voice: str | None = None) -> bytes:
    """Synthesise `text` with macOS `say` and return 16 kHz mono PCM."""
    aiff = os.path.join(workdir, "say.aiff")
    wav = os.path.join(workdir, "say.wav")
    cmd = ["say", "-o", aiff]
    if voice:
        cmd += ["-v", voice]
    subprocess.run([*cmd, text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{SAMPLE_RATE}", "-c", "1", aiff, wav],
                   check=True)
    return read_wav(wav)


def chunks(pcm: bytes) -> list[bytes]:
    """Split into whole seconds, padding the last one with silence."""
    out = [pcm[i:i + STEP_BYTES] for i in range(0, len(pcm), STEP_BYTES)]
    if out and len(out[-1]) < STEP_BYTES:
        out[-1] += b"\x00" * (STEP_BYTES - len(out[-1]))
    return out


def grab_frame(path: str, max_width: int) -> bool:
    """Save the current screen to `path` (PNG). Uses the system tool so the bench has no
    dependency on the platform layer."""
    r = subprocess.run(["screencapture", "-x", "-t", "png", path], check=False)
    if r.returncode != 0 or not os.path.exists(path):
        return False
    subprocess.run(["sips", "--resampleWidth", str(max_width), path], capture_output=True, check=False)
    return True


class Runner:
    def __init__(self, client: OmniClient, workdir: str, *, realtime: bool) -> None:
        self.client, self.workdir, self.realtime = client, workdir, realtime
        self.n = 0
        self.debug_dir = os.path.join(workdir, "out")
        os.makedirs(self.debug_dir, exist_ok=True)

    def step(self, pcm: bytes, label: str, frame: str | None = None,
             max_slice_nums: int | None = None) -> Step:
        self.n += 1
        t_start = time.perf_counter()
        wav = os.path.join(self.workdir, f"chunk_{self.n:05d}.wav")
        write_wav(wav, pcm)
        pre = self.client.prefill(wav, frame, max_slice_nums=max_slice_nums)
        t0 = time.perf_counter()
        out = self.client.decode(self.debug_dir)
        dec = (time.perf_counter() - t0) * 1000
        os.unlink(wav)
        if self.realtime:  # keep the 1 s rhythm a live microphone would have
            spare = STEP_MS / 1000 - (time.perf_counter() - t_start)
            if spare > 0:
                time.sleep(spare)
        return Step(self.n, label, round(pre, 1), round(dec, 1), out.text, out.is_listen,
                    out.first_token_ms, frame is not None)


def scenario_idle(run: Runner, rep: Report, frame_width: int) -> None:
    quiet = silence(STEP_MS)
    for _ in range(6):
        rep.steps.append(run.step(quiet, "silence"))
    frame = os.path.join(run.workdir, "frame.png")
    for _ in range(6):
        ok = grab_frame(frame, frame_width)
        rep.steps.append(run.step(quiet, "silence+frame", frame if ok else None))


def scenario_ears(run: Runner, rep: Report, commands: list[str], tail_s: int) -> None:
    quiet = silence(STEP_MS)
    results = []
    for _ in range(2):
        rep.steps.append(run.step(quiet, "lead-in"))
    for text in commands:
        pcm = say_to_pcm(text, run.workdir)
        speech_s = len(pcm) / STEP_BYTES
        heard, heard_after = "", None
        parts = chunks(pcm)
        for i, part in enumerate(parts):
            st = run.step(part, f"speech {i + 1}/{len(parts)}: {text[:28]}")
            rep.steps.append(st)
            heard += st.text
        for j in range(tail_s):
            st = run.step(quiet, "after speech")
            rep.steps.append(st)
            if st.text.strip() and heard_after is None:
                heard_after = j + 1  # whole seconds after the last speech chunk
            heard += st.text
        results.append({"said": text, "speech_s": round(speech_s, 2), "model_wrote": heard.strip(),
                        "first_text_steps_after_speech": heard_after})
    rep.notes["utterances"] = results


def scenario_eyes(run: Runner, rep: Report, frame_width: int, seconds: int,
                  max_slice_nums: int | None) -> None:
    quiet = silence(STEP_MS)
    frame = os.path.join(run.workdir, "frame.png")
    for i in range(seconds):
        ok = grab_frame(frame, frame_width)
        rep.steps.append(run.step(quiet, f"watch {i + 1}", frame if ok else None, max_slice_nums))


def scenario_replay(run: Runner, rep: Report, directory: str, tail_s: int, frames: bool) -> None:
    """Play a folder of numbered one-second .wav files (and same-named .jpg/.png frames)."""
    wavs = sorted(Path(directory).glob("*.wav"))
    for i, wav in enumerate(wavs):
        frame = next((str(wav.with_suffix(ext)) for ext in (".jpg", ".png")
                      if frames and wav.with_suffix(ext).exists()), None)
        rep.steps.append(run.step(read_wav(str(wav)), f"replay {i + 1}/{len(wavs)}", frame))
    for _ in range(tail_s):
        rep.steps.append(run.step(silence(STEP_MS), "after replay"))


def summarise(rep: Report) -> str:
    lines = [f"scenario={rep.scenario} tts={'on' if rep.use_tts else 'off'} steps={len(rep.steps)}"]
    by: dict[str, list[Step]] = {}
    for s in rep.steps:
        key = s.label.split(":")[0].split(" ")[0] + ("+frame" if s.frame and "frame" not in s.label else "")
        by.setdefault(key, []).append(s)
    lines.append(f"{'kind':16} {'n':>3} {'prefill p50':>12} {'decode p50':>11} {'total p50':>10} {'total max':>10}")
    for key, steps in by.items():
        lines.append(
            f"{key:16} {len(steps):>3} {statistics.median(s.prefill_ms for s in steps):>12.0f} "
            f"{statistics.median(s.decode_ms for s in steps):>11.0f} "
            f"{statistics.median(s.total_ms for s in steps):>10.0f} {max(s.total_ms for s in steps):>10.0f}"
        )
    over = sum(s.total_ms > STEP_MS for s in rep.steps)
    lines.append(f"steps slower than real time (> {STEP_MS} ms): {over}/{len(rep.steps)}")
    for s in rep.steps:
        if s.text.strip():
            lines.append(f"  step {s.n:>3} [{s.label[:34]:34}] wrote: {s.text.strip()[:110]!r}")
    for u in rep.notes.get("utterances", []):  # type: ignore[union-attr]
        lines.append(f"  said {u['said']!r} ({u['speech_s']} s) -> {u['model_wrote'][:110]!r} "
                     f"(first text {u['first_text_steps_after_speech']} step(s) after speech)")
    for k, v in rep.notes.items():
        if k != "utterances":
            lines.append(f"  {k}: {v}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tezdive live-bench", description=__doc__.split("\n")[0])
    ap.add_argument("--server", required=True, help="path of the llama-omni-server binary")
    ap.add_argument("--model", required=True, help="path of the MiniCPM-o LLM .gguf (other parts are found beside it)")
    ap.add_argument("--scenario", choices=["idle", "ears", "eyes", "replay"], default="idle")
    ap.add_argument("--dir", help="folder of numbered .wav (+ .jpg) steps for the replay scenario")
    ap.add_argument("--no-frames", action="store_true", help="replay: audio only")
    ap.add_argument("--tts", action="store_true", help="also generate speech output")
    ap.add_argument("--simplex", action="store_true", help="turn-based mode instead of two-way")
    ap.add_argument("--prompt", default=EARS_PROMPT, help="instructions placed in the system turn")
    ap.add_argument("--prompt-in", choices=["prefix", "suffix"], default="suffix",
                    help="where the instructions go in the system turn, around the reference voice")
    ap.add_argument("--default-prompt", action="store_true", help="keep the engine's own system prompt")
    ap.add_argument("--realtime", action="store_true", help="pace steps at one per second")
    ap.add_argument("--frame-width", type=int, default=1280)
    ap.add_argument("--max-slice-nums", type=int, default=None)
    ap.add_argument("--seconds", type=int, default=12, help="length of the eyes scenario")
    ap.add_argument("--tail", type=int, default=3, help="silent steps after each utterance")
    ap.add_argument("--commands", type=int, default=len(COMMANDS))
    ap.add_argument("--port", type=int, default=9060)
    ap.add_argument("--temp", type=float, default=0.2)
    ap.add_argument("--out", help="append the report as a JSON line")
    ap.add_argument("--no-step0", action="store_true", help="skip the system-turn step after init")
    ap.add_argument("--keep", action="store_true", help="keep the working folder and server log")
    args = ap.parse_args(argv)

    workdir = tempfile.mkdtemp(prefix="tezdive-live-bench-")
    server = OmniServer(os.path.expanduser(args.server), os.path.expanduser(args.model),
                        port=args.port, temp=args.temp, log_path=os.path.join(workdir, "server.log"))
    rep = Report(args.scenario, args.tts)
    try:
        rep.notes["server_start_s"] = round(server.start(), 1)
        client = OmniClient(port=args.port)
        prefix = suffix = None
        if not args.default_prompt and args.prompt_in == "prefix":
            prefix = f"<|im_start|>system\n{DUPLEX_LEAD} {args.prompt}\n<|audio_start|>"
            suffix = "<|audio_end|><|im_end|>\n"
        elif not args.default_prompt:  # after the reference voice, where the engine puts its own
            prefix = f"<|im_start|>system\n{DUPLEX_LEAD} You are a helpful assistant.\n<|audio_start|>"
            suffix = f"<|audio_end|>{args.prompt}<|im_end|>\n"
        rep.notes["init_s"] = round(client.init(
            output_dir=os.path.join(workdir, "tts"), use_tts=args.tts, duplex=not args.simplex,
            system_prefix=prefix, system_suffix=suffix,
            voice_wav=None if args.no_step0 else str(
                Path(server.binary).resolve().parents[2]
                / "tools/omni/assets/default_ref_audio/default_ref_audio.wav")), 1)
        run = Runner(client, workdir, realtime=args.realtime)
        if args.scenario == "idle":
            scenario_idle(run, rep, args.frame_width)
        elif args.scenario == "ears":
            scenario_ears(run, rep, COMMANDS[: args.commands], args.tail)
        elif args.scenario == "replay":
            scenario_replay(run, rep, os.path.expanduser(args.dir), args.tail, not args.no_frames)
        else:
            scenario_eyes(run, rep, args.frame_width, args.seconds, args.max_slice_nums)
        rep.notes["server_rss_mb"] = round(server.rss_mb() or 0)
        wavs = list(Path(workdir, "tts").rglob("*.wav"))
        rep.notes["speech_files"] = len(wavs)
    finally:
        server.stop()
        print(summarise(rep))
        if args.out:
            with open(args.out, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"scenario": rep.scenario, "use_tts": rep.use_tts,
                                     "steps": [asdict(s) for s in rep.steps], "notes": rep.notes}) + "\n")
        if args.keep:
            print(f"kept: {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
