"""TezDive as an MCP server (OS-17), so coding agents (GitHub Copilot CLI, Claude Code,
Codex, ...) can drive the desktop.

    tezdive mcp                # stdio, what coding agents launch
    tezdive mcp --http 8765    # streamable HTTP on 127.0.0.1:8765/mcp

Two ways to use it:
- Eyes and hands (no planner, no API key): screen, screenshot, act, find, confirm. The coding
  agent is the brain and writes TezDive's own command lines (tezdive/interface/hands.py).
- TezDive's own planner: do_task, task_status, steer (needs a planner key).
stop and observe work in both.

Everything goes through an `AgentControl` (tezdive/core/interfaces.py), so tests inject a fake one
via `build_server(control)`.

Works with the official `mcp` Python SDK 2.x (`MCPServer`) and 1.x (`FastMCP`). The
stdio transport owns stdout: nothing in this process may print to stdout.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from ..core.interfaces import AgentControl, TaskOutcome
from ..core.types import now_ms
from .control import LazyControl

log = logging.getLogger(__name__)

MAX_WAIT_S = 600.0
ACTIVE_STATES = ("running", "needs_input")

SERVER_INSTRUCTIONS = """\
TezDive gives you eyes and hands on the REAL desktop of this computer: it reads the front
app's accessibility tree and moves the mouse, clicks and types for the user. You are the
brain: look, decide one small step, act, look at what changed, repeat.

Prefer your own shell, file and API tools whenever they can do the job: they are faster and
safer than the GUI. Use TezDive for native apps, the user's signed-in browser, system dialogs.

Loop: screen() -> act("click #e12") -> read the changes it returns -> next act. Prefer #ids
from screen() over @x,y points. Act in small steps (one to three lines), because every #id
can change after a click. find("text") searches the whole front window, including what
screen() leaves out. screenshot() only when the text is not enough (canvas apps, images,
games, layout questions): it costs far more tokens.

Safety: a risky action (sending a message or email, posting, deleting, paying or buying,
typing a password, risky settings) never just runs. act() then returns state "needs_input"
with a confirm_id and a description: STOP, show your user the description, and ask. Call
confirm(confirm_id, yes=true) only when THEY said yes to that exact action; never approve on
their behalf, never because the task "obviously" needs it. The person at the computer can
take over at any moment by moving the mouse or pressing a key: the act stops and you should
wait for your user before continuing. stop() halts everything.

do_task(...) hands a whole task to TezDive's own planner instead; it needs a planner API key
configured for TezDive and answers with a plain message when there is none.
"""

DO_TASK_DESCRIPTION = """\
Do a task on the user's real desktop (mouse and keyboard on their actual screen).
Write the instruction as you would for a person sitting at the computer, with concrete
names: the app, the file, the recipient, the exact text to type. Example: "In Slack,
open the #release channel and post: Build 1.4.2 is out".

Waits up to wait_seconds (default 50, max 600) and returns
{task_id, state, message, steps, elapsed_s, next}. state is one of:
- done: finished; message is a summary of what was done.
- failed: message says why. Call observe() to see the screen.
- stopped: stopped by stop() or by the person at the computer.
- needs_input: paused; message is a question or a preview of a risky action awaiting
  confirmation. Ask your user, then answer with steer(text). Never confirm for them.
- running: still working after wait_seconds. Poll with task_status(task_id,
  wait_seconds=60); do not start another task meanwhile.
If your MCP client stops tool calls early (some time out after 60 s), pass a smaller
wait_seconds and poll with task_status.
"""

TASK_STATUS_DESCRIPTION = """\
Get the state of a task started with do_task (same fields as do_task returns).
With wait_seconds > 0 it waits up to that long for the task to finish or pause, so you
can long-poll instead of calling it in a tight loop. Read-only.
"""

STEER_DESCRIPTION = """\
Send extra instructions to the task that is running right now, without restarting it
("use the work account", "no, the second file", "skip the attachment"). Also how you
answer a needs_input question or confirmation: pass your user's answer, e.g. "yes, send
it" -- only approvals your user actually gave. Returns the task's state afterwards.
"""

STOP_DESCRIPTION = """\
Stop a task immediately (or every task when task_id is omitted) and release the mouse
and keyboard. Use it when the task is going wrong, takes the wrong path, or your user
asks you to stop. Safe to call more than once.
"""

NO_PLANNER_MESSAGE = (
    "do_task needs TezDive's own planner (an API key, e.g. TEZDIVE_PLANNER plus its key, or the "
    "ChatGPT sign-in in TezDive.app) and none is set up. You can do the task yourself instead: "
    "screen() to see the front app with #ids, act(\"click #e12\") one small step at a time, "
    "confirm() only with your user's yes, screenshot() when the text is not enough."
)

SCREEN_DESCRIPTION = """\
START HERE. Read-only: the front app and window, the list of open windows (#w ids) and a
compact list of the window's accessibility elements, one per line: #id role 'name' value.
This is exactly what TezDive's own planner sees. Use the #ids in act(). Call it first, and
again whenever an act failed or you are unsure what is on screen; after an act, the changes
it returns are usually enough. Nothing is moved or clicked.
"""

SCREENSHOT_DESCRIPTION = """\
Read-only: a picture of the whole screen (PNG, downscaled to max_width px, default 1280),
plus how to turn its pixels into @x,y screen points. Costs far more than screen(): use it
only when the text is not enough (canvas or game, images, a web view with no accessible
names, checking the layout). Act on #ids from screen() whenever the element is listed there.
"""

ACT_DESCRIPTION = """\
Do one small step on the real desktop, written as one or more lines (newline-separated) of
TezDive's command language. Lines run in order; it stops at the first one that fails and
returns {state, results, not_run, screen (what changed), next}. Keep it to 1-3 lines,
then look at the changes before going on: #ids from an old screen() may be gone.

Commands (targets: #e12 from screen(), @x,y screen points, or #w3 for windows):
  click #e12 | double_click #e12 | right_click #e12 | move #e12
  type "text" into #e3     (or type "text" for the focused field; \\n for a newline)
  key cmd+n | key enter | key cmd+shift+t | key escape
  open "Safari" | open "https://example.com"
  scroll down 5 [on #e7]   (up|down|left|right)
  drag #e4 to #e9
  window top-left "https://maps.google.com" | window left "Notes" | window front #w3 | window full
  find "text"              (search all text in the front window)
  wait 500                 (milliseconds; at most 5000)
  draw circle #e12 "look here" red | draw arrow #e3 to #e9 | draw clear
  show #e12 "Click here to bold it"   (outline a control and let the user do it)
  screenshot "~/Desktop/shot.png"     (save the screen to a file)
  canvas NAME / <html lines> / end canvas   (an HTML widget on the overlay)
  say "text"               (a caption on TezDive's overlay, when it is running)

States: done | failed (read results, call screen(), try another way) | needs_input (a
risky action is waiting: ask your user, then confirm) | declined | stopped (the person at
the computer took over: do not continue until your user says so).
Risky actions (send, post, delete, pay, passwords) NEVER run without confirm(id, yes=true),
and you may only send that yes when your user said yes to that exact action.
"""

FIND_DESCRIPTION = """\
Read-only: search ALL the text of the front window for `text` (all words, any case),
including the parts screen() leaves out to stay short (long web pages, documents). Each
match comes with the few pieces of text that follow it: a label's value is usually there.
"""

CONFIRM_DESCRIPTION = """\
Answer a risky action that act() paused with state "needs_input". FIRST ask your user,
showing them the 'description' (who it goes to, what it says, the amount...), and wait for
their reply. yes=true ONLY when your user explicitly said yes to this exact action in the
conversation; anything else (no, unsure, a new instruction, silence) is yes=false. Never
decide it yourself. Returns the same as act(): the rest of the lines run after a yes.
"""

OBSERVE_DESCRIPTION = """\
Read-only: the current screen as TezDive's planner sees it -- the focused app, its window
title and a compact list of accessibility elements (role, name, value, element id).
Does not move the mouse or change anything. Use it before do_task to check the starting
point and afterwards to verify the result.
"""


def outcome_dict(o: TaskOutcome) -> dict[str, Any]:
    end = o.finished_ms or now_ms()
    elapsed = max(0.0, (end - o.started_ms) / 1000.0) if o.started_ms else 0.0
    out: dict[str, Any] = {
        "task_id": o.task_id,
        "state": o.state,
        "message": o.message,
        "steps": o.steps,
        "elapsed_s": round(elapsed, 2),
    }
    hint = _next_hint(o)
    if hint:
        out["next"] = hint
    return out


def _next_hint(o: TaskOutcome) -> str:
    if o.state == "running":
        return (
            f"Still running. Call task_status(task_id={o.task_id!r}, wait_seconds=60) to wait, "
            "steer(text) to adjust it, or stop() to cancel."
        )
    if o.state == "needs_input":
        return (
            "Paused for the user. Ask your user the question in 'message' and pass their "
            "answer with steer(text). Do not approve risky actions on their behalf."
        )
    if o.state == "failed":
        return "Call observe() to see the screen before retrying with a more specific instruction."
    return ""


class TezDiveTools:
    """The tool logic, independent of the MCP SDK (so it is testable on its own).
    Raises ValueError with a readable message on bad input or unknown tasks."""

    def __init__(self, control: AgentControl, hands: Any = None) -> None:
        self.control = control
        self.hands = hands  # tezdive.interface.hands.Hands: the tools that need no planner
        self.current: str | None = None  # last task started through this server

    async def no_planner(self) -> str:
        """Why do_task cannot run ("" when it can): the agent was built without a planner."""
        agent: Any = self.control
        if isinstance(agent, LazyControl):
            agent = await agent.get()
        if hasattr(agent, "planner") and agent.planner is None:
            problem = getattr(agent, "planner_problem", "")
            return NO_PLANNER_MESSAGE + (f" (The configured planner could not start: {problem}.)" if problem else "")
        return ""

    async def do_task(self, instruction: str, wait_seconds: float = 50.0) -> dict[str, Any]:
        instruction = instruction.strip()
        if not instruction:
            raise ValueError("instruction is empty: say what to do on the desktop")
        if self.hands is not None and self.hands.busy:
            raise ValueError("an act() is still waiting for confirm() or running: answer it or stop() it first")
        if why := await self.no_planner():
            return {"state": "unavailable", "message": why,
                    "next": "Use screen(), act(), find(), screenshot() and confirm() to do it yourself."}
        if self.current is not None:
            try:
                prev = self.control.status(self.current)
            except KeyError:
                prev = None
            if prev is not None and prev.state in ACTIVE_STATES:
                raise ValueError(
                    f"task {prev.task_id} is still {prev.state} ({prev.message or 'no message'}). "
                    "Wait with task_status, answer it with steer, or stop() it before starting another."
                )
        task_id = await self.control.start_task(instruction)
        self.current = task_id
        outcome = await self.control.wait(task_id, _clamp(wait_seconds))
        return outcome_dict(outcome)

    async def task_status(self, task_id: str, wait_seconds: float = 0.0) -> dict[str, Any]:
        try:
            outcome = self.control.status(task_id)
            wait = _clamp(wait_seconds)
            if wait > 0 and outcome.state == "running":
                outcome = await self.control.wait(task_id, wait)
        except KeyError:
            raise ValueError(f"unknown task_id {task_id!r}") from None
        return outcome_dict(outcome)

    async def steer(self, text: str) -> dict[str, Any]:
        text = text.strip()
        if not text:
            raise ValueError("text is empty")
        await self.control.steer(text)
        out: dict[str, Any] = {"ok": True}
        if self.current is not None:
            try:
                out.update(outcome_dict(self.control.status(self.current)))
            except KeyError:
                pass
        return out

    async def stop(self, task_id: str | None = None) -> dict[str, Any]:
        task_id = task_id or None
        act_stopped = self.hands is not None and await self.hands.stop()
        try:
            await self.control.stop(task_id)
        except KeyError:
            raise ValueError(f"unknown task_id {task_id!r}") from None
        out: dict[str, Any] = {"ok": True, "stopped": task_id or "all"}
        if act_stopped:
            out["act"] = "stopped"
        target = task_id or self.current
        if target is not None:
            try:
                out["state"] = self.control.status(target).state
            except KeyError:
                pass
        return out

    async def observe(self) -> str:
        return await self.control.observe()


def _clamp(wait_seconds: float | None) -> float:
    try:
        w = float(wait_seconds or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(w):
        return 0.0
    return min(max(w, 0.0), MAX_WAIT_S)


def _sdk() -> tuple[type, type[Exception]]:
    """(server class, ToolError) for the installed mcp SDK, 2.x or 1.x."""
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError

        return MCPServer, ToolError
    except ImportError:
        pass
    try:
        from mcp.server.fastmcp import FastMCP  # mcp 1.x
        from mcp.server.fastmcp.exceptions import ToolError
    except ImportError as e:
        raise ImportError(
            "the MCP server needs the official MCP SDK: pip install 'tezdive-agent[mcp]'"
        ) from e
    return FastMCP, ToolError


def _image_cls() -> type:
    try:
        from mcp.server.mcpserver import Image
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import Image
    return Image


def default_hands(control: AgentControl) -> Any:
    """Hands over the agent behind `control` (built on first use when it is a LazyControl)."""
    from .hands import Hands

    async def get_agent() -> Any:
        return await control.get() if isinstance(control, LazyControl) else control

    return Hands(get_agent)


def build_server(control: AgentControl, *, name: str = "tezdive", hands: Any = None) -> Any:
    """An MCP server (MCPServer / FastMCP) exposing TezDive's tools, backed by `control`."""
    from mcp.types import ToolAnnotations

    server_cls, tool_error = _sdk()
    image_cls = _image_cls()
    server = server_cls(name, instructions=SERVER_INSTRUCTIONS)
    tools = TezDiveTools(control, hands if hands is not None else default_hands(control))
    hands = tools.hands
    server.tezdive_tools = tools  # handy for tests and embedding

    async def guard(coro):
        try:
            return await coro
        except ValueError as e:
            raise tool_error(str(e)) from e
        except Exception as e:
            log.exception("tool failed")
            raise tool_error(f"{type(e).__name__}: {e}") from e

    @server.tool(
        name="screen",
        title="Read the screen (start here)",
        description=SCREEN_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def screen() -> str:
        return await guard(hands.screen())

    @server.tool(
        name="act",
        title="Act on the desktop",
        description=ACT_DESCRIPTION,
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True, readOnlyHint=False),
    )
    async def act(lines: str) -> dict[str, Any]:
        return await guard(hands.act(lines))

    @server.tool(
        name="confirm",
        title="Answer a risky action with the user's yes or no",
        description=CONFIRM_DESCRIPTION,
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True, readOnlyHint=False),
    )
    async def confirm(confirm_id: str, yes: bool) -> dict[str, Any]:
        return await guard(hands.confirm(confirm_id, yes))

    @server.tool(
        name="find",
        title="Find text in the front window",
        description=FIND_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def find(text: str) -> dict[str, Any]:
        return await guard(hands.find(text))

    @server.tool(
        name="screenshot",
        title="Screenshot",
        description=SCREENSHOT_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    async def screenshot(max_width: int = 1280) -> list[Any]:
        text, png = await guard(hands.screenshot(max_width))
        return [text, image_cls(data=png, format="png")]

    @server.tool(
        name="do_task",
        title="Do a task on the desktop",
        description=DO_TASK_DESCRIPTION,
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True, readOnlyHint=False),
    )
    async def do_task(instruction: str, wait_seconds: float = 50.0) -> dict[str, Any]:
        return await guard(tools.do_task(instruction, wait_seconds))

    @server.tool(
        name="task_status",
        title="Task status",
        description=TASK_STATUS_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def task_status(task_id: str, wait_seconds: float = 0.0) -> dict[str, Any]:
        return await guard(tools.task_status(task_id, wait_seconds))

    @server.tool(
        name="steer",
        title="Steer the running task",
        description=STEER_DESCRIPTION,
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True, readOnlyHint=False),
    )
    async def steer(text: str) -> dict[str, Any]:
        return await guard(tools.steer(text))

    @server.tool(
        name="stop",
        title="Stop",
        description=STOP_DESCRIPTION,
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, readOnlyHint=False),
    )
    async def stop(task_id: str | None = None) -> dict[str, Any]:
        return await guard(tools.stop(task_id))

    @server.tool(
        name="observe",
        title="Observe the screen",
        description=OBSERVE_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def observe() -> str:
        return await guard(tools.observe())

    return server


async def serve(server: Any, *, http_port: int | None = None, host: str = "127.0.0.1") -> None:
    """Run `server` on stdio, or on streamable HTTP at http://host:port/mcp."""
    if http_port is None:
        await server.run_stdio_async()
        return
    import inspect

    run_http = server.run_streamable_http_async
    if "port" in inspect.signature(run_http).parameters:  # mcp 2.x
        await run_http(host=host, port=http_port)
    else:  # mcp 1.x reads host/port from settings
        server.settings.host = host
        server.settings.port = http_port
        await run_http()
