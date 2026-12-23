"""Minimal client for llama-omni-server (MiniCPM-o 4.5 on llama.cpp-omni).

The server works in steps: `prefill` takes the paths of a 1 second, 16 kHz WAV chunk and an
optional PNG frame, then `decode` streams back any text the model writes for that step (server-
sent events). Paths, not bytes: the server reads the files itself, so it must run on this machine.

Blocking on purpose (stdlib only); async callers wrap calls in asyncio.to_thread.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class OmniError(RuntimeError):
    pass


@dataclass
class StepText:
    text: str = ""
    is_listen: bool = False  # the model chose to stay silent / hand the turn back
    end_of_turn: bool = False
    first_token_ms: float | None = None  # from the decode request to the first text
    events: int = 0


@dataclass
class OmniServer:
    """Starts llama-omni-server and stops it again. The server is bound to 127.0.0.1: its own
    default is every network interface, which would expose the microphone stream's model."""

    binary: str
    model: str
    port: int = 9060
    ctx_size: int = 8192
    temp: float = 0.2
    extra_args: list[str] = field(default_factory=list)
    log_path: str | None = None
    proc: subprocess.Popen[bytes] | None = None

    def start(self, timeout_s: float = 120.0) -> float:
        """Returns seconds until /health answered."""
        cwd = Path(self.binary).resolve().parents[2]  # repo root: default assets are relative
        log = open(self.log_path, "ab") if self.log_path else subprocess.DEVNULL  # noqa: SIM115
        cmd = [
            self.binary, "--host", "127.0.0.1", "--port", str(self.port), "--model", self.model,
            "-ngl", "99", "--ctx-size", str(self.ctx_size), "--repeat-penalty", "1.05",
            "--temp", str(self.temp), *self.extra_args,
        ]
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(cmd, cwd=cwd, stdout=log, stderr=log)
        client = OmniClient(port=self.port)
        while time.perf_counter() - t0 < timeout_s:
            if self.proc.poll() is not None:
                raise OmniError(f"llama-omni-server exited with code {self.proc.returncode}")
            if client.healthy():
                return time.perf_counter() - t0
            time.sleep(0.25)
        self.stop()
        raise OmniError(f"llama-omni-server not healthy after {timeout_s:.0f}s")

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc = None

    def rss_mb(self) -> float | None:
        """Resident memory of the server process, in MB."""
        if self.proc is None:
            return None
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(self.proc.pid)],
                             capture_output=True, text=True, check=False).stdout.strip()
        return int(out) / 1024 if out.isdigit() else None


class OmniClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 9060, timeout_s: float = 120.0) -> None:
        self.host, self.port, self.timeout_s = host, port, timeout_s
        self.cnt = 0  # prefill counter: never resets inside a session

    def _conn(self, timeout: float | None = None) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout_s)

    def _post(self, path: str, body: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        conn = self._conn(timeout)
        try:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", "replace")
            if resp.status != 200:
                raise OmniError(f"{path} -> HTTP {resp.status}: {raw[:300]}")
            return json.loads(raw) if raw.strip() else {}
        finally:
            conn.close()

    def healthy(self) -> bool:
        conn = self._conn(2.0)
        try:
            conn.request("GET", "/health")
            return conn.getresponse().status == 200
        except OSError:
            return False
        finally:
            conn.close()

    def init(
        self,
        *,
        output_dir: str,
        use_tts: bool = False,
        duplex: bool = True,
        media_type: int = 2,
        system_prefix: str | None = None,
        system_suffix: str | None = None,
        voice_wav: str | None = None,
        timeout_s: float = 300.0,
    ) -> float:
        """Load the model parts and start a session. Returns seconds taken.

        `system_prefix` / `system_suffix` replace the text around the reference-voice audio in
        the system turn (the engine calls them voice_clone_prompt and assistant_prompt)."""
        os.makedirs(output_dir, exist_ok=True)
        body: dict[str, Any] = {
            "media_type": media_type, "use_tts": use_tts, "duplex_mode": duplex,
            "output_dir": output_dir,
        }
        if system_prefix is not None:
            body["voice_clone_prompt"] = system_prefix
        if system_suffix is not None:
            body["assistant_prompt"] = system_suffix
        t0 = time.perf_counter()
        self._post("/v1/stream/omni_init", body, timeout_s)
        self.cnt = 0
        if voice_wav:
            # Step 0 writes the system turn (with the reference voice) into the model's context.
            # The engine's README says omni_init does this itself; the server code does not.
            self.prefill(voice_wav, cnt=0)
        return time.perf_counter() - t0

    def prefill(
        self, audio_wav: str, frame_png: str | None = None, *, cnt: int | None = None,
        text: str | None = None, max_slice_nums: int | None = None,
    ) -> float:
        """Feed one step. Returns milliseconds taken."""
        if cnt is None:
            self.cnt += 1
            cnt = self.cnt
        body: dict[str, Any] = {"audio_path_prefix": audio_wav, "cnt": cnt}
        if frame_png:
            body["img_path_prefix"] = frame_png
        if text:
            body["text"] = text
        if max_slice_nums is not None:
            body["max_slice_nums"] = max_slice_nums
        t0 = time.perf_counter()
        self._post("/v1/stream/prefill", body)
        return (time.perf_counter() - t0) * 1000

    def decode_events(self, debug_dir: str) -> Iterator[dict[str, Any]]:
        """Yield the server-sent events of one decode step."""
        conn = self._conn()
        try:
            conn.request("POST", "/v1/stream/decode", json.dumps({"debug_dir": debug_dir, "stream": True}),
                         {"Content-Type": "application/json"})
            resp = conn.getresponse()
            if resp.status != 200:
                raise OmniError(f"decode -> HTTP {resp.status}: {resp.read()[:300]!r}")
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                with contextlib.suppress(ValueError):
                    yield json.loads(data)
        finally:
            conn.close()

    def decode(self, debug_dir: str) -> StepText:
        out = StepText()
        t0 = time.perf_counter()
        parts: list[str] = []
        for ev in self.decode_events(debug_dir):
            out.events += 1
            content = ev.get("content") or ""
            if content:
                if out.first_token_ms is None:
                    out.first_token_ms = (time.perf_counter() - t0) * 1000
                parts.append(content)
            out.is_listen = out.is_listen or bool(ev.get("is_listen"))
            out.end_of_turn = out.end_of_turn or bool(ev.get("end_of_turn"))
        out.text = "".join(parts)
        return out
