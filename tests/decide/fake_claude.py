"""A stand-in for `claude -p --input-format stream-json --output-format stream-json`.

The event shapes are the ones Claude Code 2.1.348 wrote in a real session (init, stream_event
deltas, assistant, result with usage, interrupt control_response, the not-signed-in result).

FAKE_CLAUDE_LOG: a file that gets one JSON line per start ({"argv": ...}) and per input line,
each with the "pid" of the process that wrote it.
FAKE_CLAUDE_MODE:
  ok           answer each user message with `say "turn N: <k> images: <first words>"`
  slow         stream 200 short deltas, 20 ms apart; an interrupt stops it
  die-once     exit(3) on the first user message ever (FAKE_CLAUDE_STATE marks that it happened)
  die-always   exit(3) on every user message
  die-mid      stream two deltas, then exit(3)
  hang         read the message and never answer
  signed-out   the synthetic "Not logged in" answer
  limit        a rate-limit error result
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time

HELP = """Usage: claude [options]
  --include-partial-messages  --input-format <format>  --output-format <format>  --verbose
  --model <model>  --system-prompt <prompt>  --tools <tools...>  --strict-mcp-config
  --setting-sources <sources>  --no-session-persistence  --disable-slash-commands
  --effort <level>  (Explicitly provide context via: --system-prompt[-file])
"""

MODE = os.environ.get("FAKE_CLAUDE_MODE", "ok")
LOG = os.environ.get("FAKE_CLAUDE_LOG")
SID = "fake-session"


def log(obj: object) -> None:
    if LOG:
        with open(LOG, "a") as f:
            f.write(json.dumps({**obj, "pid": os.getpid()}) + "\n")


def out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def model() -> str:
    argv = sys.argv
    m = argv[argv.index("--model") + 1] if "--model" in argv else "sonnet"
    return {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5", "haiku": "claude-haiku-5-5"}.get(m, m)


def ev(event: dict) -> None:
    out({"type": "stream_event", "event": event, "session_id": SID, "parent_tool_use_id": None})


USAGE = {"input_tokens": 3, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 4000, "output_tokens": 12}


def answer(text_chunks: list[str], lines: queue.Queue, delay: float = 0.0) -> None:
    out({"type": "system", "subtype": "init", "session_id": SID, "model": model(), "tools": [],
         "apiKeySource": "none"})
    ev({"type": "message_start", "message": {"model": model(), "usage": {**USAGE, "output_tokens": 1}}})
    ev({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
    sent: list[str] = []
    for chunk in text_chunks:
        if delay:
            try:
                line = lines.get(timeout=delay)
            except queue.Empty:
                line = None
            if line is not None:
                msg = json.loads(line)
                log(msg)
                if msg.get("type") == "control_request" and msg["request"]["subtype"] == "interrupt":
                    out({"type": "control_response", "response": {"subtype": "success",
                                                                  "request_id": msg["request_id"]}})
                    out({"type": "assistant", "message": {"model": model(), "role": "assistant",
                                                          "content": [{"type": "text", "text": "".join(sent)}]}})
                    ev({"type": "message_delta", "delta": {}, "usage": {**USAGE, "output_tokens": len(sent)}})
                    out({"type": "user", "message": {"role": "user", "content": [
                        {"type": "text", "text": "[Request interrupted by user]"}]}})
                    out({"type": "result", "subtype": "error_during_execution", "is_error": False,
                         "usage": {"input_tokens": 0, "output_tokens": 0}, "session_id": SID})
                    return
        ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": chunk}})
        sent.append(chunk)
    out({"type": "assistant", "message": {"model": model(), "role": "assistant",
                                          "content": [{"type": "text", "text": "".join(sent)}]}})
    ev({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": USAGE})
    ev({"type": "message_stop"})
    out({"type": "result", "subtype": "success", "is_error": False, "result": "".join(sent), "usage": USAGE,
         "session_id": SID})


def main() -> None:
    if "--help" in sys.argv:
        print(HELP)
        return
    log({"argv": sys.argv[1:], "cwd": os.getcwd(), "has_api_key": "ANTHROPIC_API_KEY" in os.environ})
    lines: queue.Queue = queue.Queue()

    def reader() -> None:
        for line in sys.stdin:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    turn = 0
    while True:
        line = lines.get()
        if line is None:
            return
        msg = json.loads(line)
        log(msg)
        if msg.get("type") != "user":
            continue
        turn += 1
        content = msg["message"]["content"]
        images = sum(1 for b in content if b["type"] == "image")
        words = " ".join(b["text"] for b in content if b["type"] == "text").split()[:4]
        state = os.environ.get("FAKE_CLAUDE_STATE", "")
        if MODE == "die-always" or (MODE == "die-once" and state and not os.path.exists(state)):
            if state:
                open(state, "w").close()
            sys.stderr.write("fake crash\n")
            sys.exit(3)
        if MODE == "hang":
            time.sleep(3600)
        if MODE == "signed-out":
            out({"type": "system", "subtype": "init", "session_id": SID, "model": model()})
            out({"type": "assistant", "error": "authentication_failed", "message": {
                "model": "<synthetic>", "role": "assistant",
                "content": [{"type": "text", "text": "Not logged in · Please run /login"}]}})
            out({"type": "result", "subtype": "success", "is_error": True, "api_error": "no_credential",
                 "result": "Not logged in · Please run /login", "usage": {}, "session_id": SID})
            continue
        if MODE == "limit":
            out({"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429,
                 "result": "Claude AI usage limit reached", "usage": {}, "session_id": SID})
            continue
        if MODE == "die-mid":
            out({"type": "system", "subtype": "init", "session_id": SID, "model": model()})
            for chunk in ("say ", '"half'):
                ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": chunk}})
            sys.exit(3)
        if MODE == "slow":
            answer([f"{i}\n" for i in range(200)], lines, delay=0.02)
            continue
        text = f'say "turn {turn}: {images} images: {" ".join(words)}"\n'
        answer([text[i:i + 5] for i in range(0, len(text), 5)], lines)


if __name__ == "__main__":
    main()
