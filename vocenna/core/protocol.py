"""The planner's line protocol: one command per line, so each can run as soon as it is complete.

Grammar (case-insensitive verbs):

    click <target>                 double_click <target>       right_click <target>
    move <target>                  drag <target> to <target>
    scroll <up|down|left|right> [<n>] [on <target>]
    scroll to <#id|"text on the page">
    type "<text>" [into <target>]
    key <combo>                    e.g. key cmd+shift+t, key enter
    open "<app name or url>"
    set_volume <0-100|up|down|mute|unmute> [<n>]
    playback <play|pause|next|previous>
    wait <ms>
    say "<text>"                   ask "<question>"            done "<summary>"
    screenshot ["<path>" [<target> | <corner> to <corner>]]

    <target> := #e12               an accessibility element id from the last tree
              | @120,340           a screen point
              | "<description>"    resolved by the pointer model

Lines that are blank or start with `//` are ignored. Anything else that does not
parse raises ParseError, which the runner reports back to the planner.
"""

from __future__ import annotations

import json
import re

from .types import SCROLL_SCREEN, VOLUME_STEP, Action, ActionKind, Point, Target


class ParseError(ValueError):
    pass


_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|\S+')
_POINT = re.compile(r"^@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)$")
_WINDOW = re.compile(r"^#(w\d+)$")  # #w3 from the list of open windows
WINDOW_VERBS = ("front", "close")  # besides the places
_ELEMENT = re.compile(r"^#((?:e|face)\d+)$")  # #e12 from the tree; #face1 from a `faces` line
# place -> (x, y, w, h) as fractions of the usable screen
WINDOW_PLACES: dict[str, tuple[float, float, float, float] | None] = {
    "full": (0, 0, 1, 1), "left": (0, 0, .5, 1), "right": (.5, 0, .5, 1), "top": (0, 0, 1, .5),
    "bottom": (0, .5, 1, .5), "top-left": (0, 0, .5, .5), "top-right": (.5, 0, .5, .5),
    "bottom-left": (0, .5, .5, .5), "bottom-right": (.5, .5, .5, .5), "center": (.15, .1, .7, .8),
    "minimize": None,
}
_PLACE_WORDS = {"maximize": "full", "maximise": "full", "minimise": "minimize", "centre": "center",
                "topleft": "top-left", "topright": "top-right", "bottomleft": "bottom-left",
                "bottomright": "bottom-right", "fullwidth": "full", "focus": "front", "raise": "front"}
DRAW_SHAPES = {"circle", "box", "arrow", "underline", "label", "line"}
_SHAPE_WORDS = {"ring": "circle", "ellipse": "circle", "rect": "box", "rectangle": "box", "square": "box",
                "highlight": "box", "tag": "label", "name": "label", "text": "label", "path": "line",
                "freehand": "line", "pointer": "arrow"}
DRAW_COLOURS = {"red", "orange", "yellow", "green", "blue", "purple", "pink", "white", "black"}
_COLOUR_WORDS = {"violet": "purple", "magenta": "pink", "cyan": "blue", "gold": "yellow"}
_SIMPLE_TARGET_VERBS = {
    "click": ActionKind.CLICK,
    "double_click": ActionKind.DOUBLE_CLICK,
    "doubleclick": ActionKind.DOUBLE_CLICK,
    "right_click": ActionKind.RIGHT_CLICK,
    "rightclick": ActionKind.RIGHT_CLICK,
    "move": ActionKind.MOVE,
    "hover": ActionKind.MOVE,
}
PLAYBACK_COMMANDS = ("play", "pause", "next", "previous")
_MESSAGE_VERBS = {"say": ActionKind.SAY, "ask": ActionKind.ASK, "done": ActionKind.DONE}


def _unquote(tok: str) -> str | None:
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        try:
            return json.loads(tok)
        except json.JSONDecodeError as e:
            raise ParseError(f"bad string literal {tok}: {e}") from e
    return None


def parse_target(tok: str) -> Target:
    if m := _ELEMENT.match(tok):
        return Target(element=m.group(1))
    if m := _POINT.match(tok):
        return Target(point=Point(float(m.group(1)), float(m.group(2))))
    s = _unquote(tok)
    if s is not None and s.strip():
        return Target(description=s.strip())
    raise ParseError(f'bad target {tok!r}: use #e12, @x,y or "description"')


def format_target(t: Target) -> str:
    if t.element:
        return f"#{t.element}"
    if t.point:
        return f"@{t.point.x:g},{t.point.y:g}"
    return json.dumps(t.description or "")


def parse_line(line: str) -> Action | None:
    """Parse one planner line. Returns None for blank/comment lines."""
    raw = line.strip()
    if not raw or raw.startswith("//"):
        return None
    toks = _TOKEN.findall(raw)
    verb = toks[0].lower()
    args = toks[1:]

    if verb in _SIMPLE_TARGET_VERBS:
        if len(args) != 1:
            raise ParseError(f"{verb} takes one target: {raw}")
        return Action(_SIMPLE_TARGET_VERBS[verb], target=parse_target(args[0]), raw=raw)

    if verb == "drag":
        if len(args) != 3 or args[1].lower() != "to":
            raise ParseError(f"use: drag <target> to <target>: {raw}")
        return Action(ActionKind.DRAG, target=parse_target(args[0]), to=parse_target(args[2]), raw=raw)

    if verb == "scroll" and args and args[0].lower() == "to":
        words = " ".join(args[1:])
        if words[:1] == "#":
            return Action(ActionKind.SCROLL, target=parse_target(words), direction="to", raw=raw)
        words = (_unquote(args[1]) or "").strip() if len(args) == 2 and args[1][0] == '"' else words
        if not words or words[0] == "@":
            raise ParseError(f'use: scroll to <#id|"text">: {raw}')
        return Action(ActionKind.SCROLL, text=words, direction="to", raw=raw)

    if verb == "scroll":
        if not args or args[0].lower() not in {"up", "down", "left", "right"}:
            raise ParseError(f"use: scroll <up|down|left|right> [n] [on <target>]: {raw}")
        direction = args[0].lower()
        rest = args[1:]
        amount = SCROLL_SCREEN
        if rest and rest[0].isdigit():
            amount = int(rest[0])
            rest = rest[1:]
        target = None
        if rest:
            if len(rest) != 2 or rest[0].lower() != "on":
                raise ParseError(f"use: scroll <dir> [n] [on <target>]: {raw}")
            target = parse_target(rest[1])
        return Action(ActionKind.SCROLL, target=target, direction=direction, amount=amount, raw=raw)

    if verb == "type":
        if not args:
            raise ParseError(f'use: type "text" [into <target>]: {raw}')
        text = _unquote(args[0])
        if text is None:
            raise ParseError(f'type needs a quoted string: {raw}')
        target = None
        if len(args) > 1:
            if len(args) != 3 or args[1].lower() != "into":
                raise ParseError(f'use: type "text" [into <target>]: {raw}')
            target = parse_target(args[2])
        return Action(ActionKind.TYPE, target=target, text=text, raw=raw)

    if verb == "key":
        if len(args) != 1:
            raise ParseError(f"use: key <combo>, e.g. key cmd+shift+t: {raw}")
        return Action(ActionKind.KEY, text=args[0].lower(), raw=raw)

    if verb == "open":
        if len(args) != 1:
            raise ParseError(f'use: open "<app or url>": {raw}')
        name = _unquote(args[0])
        return Action(ActionKind.OPEN, text=name if name is not None else args[0], raw=raw)

    if verb == "quit":
        if len(args) > 1:
            raise ParseError(f'use: quit ["<app>"]: {raw}')
        return Action(ActionKind.QUIT, text=(_unquote(args[0]) or args[0]) if args else "", raw=raw)

    if verb == "set_volume":
        words = [a.lower().rstrip("%") for a in args]
        if len(words) == 1 and words[0].isdigit():
            return Action(ActionKind.VOLUME, amount=min(int(words[0]), 100), raw=raw)
        if len(words) == 1 and words[0] in ("mute", "unmute"):
            return Action(ActionKind.VOLUME, direction=words[0], raw=raw)
        if words and words[0] in ("up", "down") and (len(words) == 1 or len(words) == 2 and words[1].isdigit()):
            return Action(ActionKind.VOLUME, direction=words[0], raw=raw,
                          amount=min(int(words[1]), 100) if len(words) == 2 else VOLUME_STEP)
        raise ParseError(f"use: set_volume <0-100|up|down|mute|unmute> [n]: {raw}")

    if verb == "playback":
        if len(args) != 1 or args[0].lower() not in PLAYBACK_COMMANDS:
            raise ParseError(f"use: playback <{'|'.join(PLAYBACK_COMMANDS)}>: {raw}")
        return Action(ActionKind.PLAYBACK, text=args[0].lower(), raw=raw)

    if verb == "show":
        # show #e12 "Click Format, then Bold"   |   show "Nothing to click here: just watch"
        if len(args) == 2:
            text = _unquote(args[1])
            if text is None:
                raise ParseError(f'use: show <target> "<what to do>": {raw}')
            return Action(ActionKind.SHOW, target=parse_target(args[0]), text=text, raw=raw)
        if len(args) == 1 and (text := _unquote(args[0])) is not None:
            return Action(ActionKind.SHOW, text=text, raw=raw)
        raise ParseError(f'use: show <target> "<what to do>": {raw}')

    if verb == "faces":
        return Action(ActionKind.FACES, raw=raw)

    if verb == "ignore":
        return Action(ActionKind.IGNORE, raw=raw)

    if verb in ("remember", "forget"):
        what = _unquote(args[0]) if len(args) == 1 else " ".join(args)
        if not what or not what.strip():
            raise ParseError(f'use: {verb} "<what>": {raw}')
        return Action(ActionKind.REMEMBER if verb == "remember" else ActionKind.FORGET, text=what.strip(), raw=raw)

    if verb == "draw":
        return _parse_draw(args, raw)

    if verb == "canvas":
        return _parse_canvas(args, raw)

    if verb == "window":
        # window top-left  |  window front #w3  |  window minimize "Photo Booth"
        # window top-right "https://..."  (a new browser window, put there)
        place = _PLACE_WORDS.get(args[0].lower(), args[0].lower()) if args else ""
        which = _WINDOW.match(args[1]) if len(args) == 2 else None
        app = _unquote(args[1]) if len(args) == 2 and which is None else ""
        if (place not in WINDOW_PLACES and place not in WINDOW_VERBS) or len(args) > 2 or app is None:
            raise ParseError(f'use: window <{"|".join([*WINDOW_PLACES, *WINDOW_VERBS])}> '
                             f'[#w3 | "app" | "https://..."]: {raw}')
        return Action(ActionKind.WINDOW, shape=place, text=app, raw=raw,
                      target=Target(element=which.group(1)) if which else None)

    if verb == "screenshot":
        # screenshot   |   screenshot "~/Desktop/receipt.png"
        # a part of the screen:   screenshot "desktop" #e12   |   screenshot "desktop" @10,20 to @300,200
        if args and args[0][:1] in ("#", "@"):
            args = ['"desktop"', *args]
        path = _unquote(args[0]) if args else ""
        if path is None or len(args) == 1:
            path, args = path or " ".join(args), args[:1]
        part = args[1:]
        if part[1:2] and part[1].lower() == "to" and len(part) == 3:
            target, to = parse_target(part[0]), parse_target(part[2])
        elif len(part) == 1 and part[0][:1] == "#":
            target, to = parse_target(part[0]), None
        elif part:
            raise ParseError(f'use: screenshot "<path>" [#e12 | @x,y to @x,y]: {raw}')
        else:
            target = to = None
        return Action(ActionKind.SCREENSHOT, text=path.strip(), target=target, to=to, raw=raw)

    if verb == "find":
        text = " ".join(args)
        q = _unquote(text) if len(args) == 1 else None
        text = (q if q is not None else text).strip()
        if not text:
            raise ParseError(f'use: find "<text to look for>": {raw}')
        return Action(ActionKind.FIND, text=text, raw=raw)

    if verb == "wait":
        if len(args) != 1 or not args[0].isdigit():
            raise ParseError(f"use: wait <milliseconds>: {raw}")
        return Action(ActionKind.WAIT, amount=int(args[0]), raw=raw)

    if verb in _MESSAGE_VERBS:
        text = " ".join(args)
        q = _unquote(text) if len(args) == 1 else None
        return Action(_MESSAGE_VERBS[verb], text=q if q is not None else text, raw=raw)

    raise ParseError(f"unknown command {verb!r}: {raw}")


_DRAW_USE = ('use: draw <circle|box|arrow|underline|label> <target> ["text"] [colour]  |  '
             'draw arrow <target> to <target> ["text"]  |  draw line @x,y @x,y ... [colour]  |  draw clear [all]')


def _parse_draw(args: list[str], raw: str) -> Action:
    if not args:
        raise ParseError(f"{_DRAW_USE}: {raw}")
    shape = _SHAPE_WORDS.get(args[0].lower(), args[0].lower())
    if shape in ("clear", "erase", "off", "none"):
        # `draw clear` keeps name tags on faces (a scoreboard redrawn mid-game took them);
        # `draw clear all` takes those too
        every = len(args) > 1 and args[1].lower().strip(".") in ("all", "everything", "tags", "labels")
        return Action(ActionKind.DRAW, shape="clear", name="all" if every else "", raw=raw)
    if shape not in DRAW_SHAPES:
        raise ParseError(f"unknown shape {args[0]!r}. {_DRAW_USE}: {raw}")
    rest = args[1:]
    text, colour = "", ""
    # trailing colour, then trailing quoted text (in either order they are unambiguous)
    for _ in range(2):
        if rest and (c := _COLOUR_WORDS.get(rest[-1].lower(), rest[-1].lower())) in DRAW_COLOURS and not colour:
            colour, rest = c, rest[:-1]
            if rest and rest[-1].lower() == "in":  # "... in blue"
                rest = rest[:-1]
        elif rest and not text and (q := _unquote(rest[-1])) is not None and (len(rest) > 1 or shape == "line"):
            text, rest = q, rest[:-1]
    if rest and rest[0].lower() in ("in", "around", "on", "at"):
        rest = rest[1:]
    if shape == "line":
        pts = [parse_target(t).point for t in rest]
        if len(pts) < 2 or any(pt is None for pt in pts):
            raise ParseError(f"a line needs two or more @x,y points: {raw}")
        return Action(ActionKind.DRAW, shape="line", points=[pt for pt in pts if pt is not None],
                      text=text, colour=colour, raw=raw)
    if len(rest) == 3 and rest[1].lower() == "to" and shape == "arrow":
        return Action(ActionKind.DRAW, shape="arrow", target=parse_target(rest[0]), to=parse_target(rest[2]),
                      text=text, colour=colour, raw=raw)
    if len(rest) != 1:
        raise ParseError(f"{_DRAW_USE}: {raw}")
    if shape == "label" and not text:
        raise ParseError(f'a label needs its text: draw label <target> "text": {raw}')
    return Action(ActionKind.DRAW, shape=shape, target=parse_target(rest[0]), text=text, colour=colour, raw=raw)


_CANVAS_USE = ("use a block: a line `canvas <name>` (or `canvas <name> at <target>`), then HTML/CSS/JS "
               "lines, then a line `end canvas`; `canvas update` ... `end canvas` runs JavaScript; "
               "`canvas clear [name]` removes")


def _parse_canvas(args: list[str], raw: str) -> Action:
    """The one-line form that CanvasBlocks makes out of a block (the planner writes the block)."""
    if not args:
        raise ParseError(f"{_CANVAS_USE}: {raw[:80]}")
    name = args[0].strip('"').lower()
    if name in ("clear", "remove", "off"):
        which = args[1].strip('"').lower() if len(args) > 1 else ""
        return Action(ActionKind.CANVAS, shape="clear", name=which, raw=raw)
    body = _unquote(args[-1]) if len(args) >= 2 else None
    if body is None or not body.strip():
        raise ParseError(f"{_CANVAS_USE}: {raw[:80]}")
    if name in ("update", "run", "js"):
        return Action(ActionKind.CANVAS, shape="update", text=body, raw=raw)
    if not re.fullmatch(r"[a-z][\w-]{0,30}", name):
        raise ParseError(f"a canvas name is one short word (letters, digits, - or _): {raw[:80]}")
    target = None
    mid = args[1:-1]
    keep = bool(mid) and mid[-1].lower() == "keep"
    if keep:
        mid = mid[:-1]
    if mid:
        if len(mid) != 2 or mid[0].lower() not in ("at", "on", "near"):
            raise ParseError(f"{_CANVAS_USE}: {raw[:80]}")
        target = parse_target(mid[1])
    return Action(ActionKind.CANVAS, shape="set", name=name, target=target, text=body, keep=keep, raw=raw)


_CANVAS_OPEN = re.compile(r"^\s*canvas\s+([A-Za-z][\w-]*)(\s+(?:at|on|near)\s+\S+)?(\s+keep)?\s*:?\s*$", re.IGNORECASE)
# "canvas score update" is how models often write an update to one canvas: it is `canvas update`
_CANVAS_UPDATE_OPEN = re.compile(r"^\s*canvas\s+[A-Za-z][\w-]*\s+(?:update|run|js)\s*:?\s*$", re.IGNORECASE)
_CANVAS_END = re.compile(r"^\s*end\s*[_ ]?canvas\s*$", re.IGNORECASE)
_FENCE_LINE = re.compile(r"^\s*```\w*\s*$")


class CanvasBlocks:
    """The planner writes canvas content as a block, so that HTML needs no escaping:

        canvas timer
        <div id="t" style="...">3</div>
        <script>...</script>
        end canvas

    `feed` takes each streamed line and passes ordinary lines through; a block comes out as one
    protocol line, `canvas timer "<the content as a JSON string>"`, when it ends."""

    def __init__(self) -> None:
        self._head = ""
        self._body: list[str] = []

    @property
    def open(self) -> bool:
        return bool(self._head)

    def feed(self, line: str) -> list[str]:
        if not self._head:
            if _CANVAS_UPDATE_OPEN.match(line):
                self._head = "canvas update"
                return []
            m = _CANVAS_OPEN.match(line)
            if m and m.group(1).lower() not in ("clear", "remove", "off"):
                self._head = f"canvas {m.group(1)}{m.group(2) or ''}{m.group(3) or ''}".strip()
                return []
            return [line]
        if _CANVAS_END.match(line):
            return self.flush()
        if not _FENCE_LINE.match(line):
            self._body.append(line)
        return []

    def flush(self) -> list[str]:
        head, body = self._head, "\n".join(self._body).strip()
        self._head, self._body = "", []
        if not head:
            return []
        return [f"{head} {json.dumps(body)}"] if body else []


_TYPED = re.compile(r'\btype\s+(?:#?\w+\s+)?"((?:[^"\\\n]|\\.)*)(?:"|$)', re.MULTILINE)
_TYPED_BARE = re.compile(r'^(\s*)type[ \t]+(?!\(\d+ characters\))(.+)$', re.MULTILINE)


def without_typed(text: str) -> str:
    """`text` with what a `type` command types replaced by its length: it may be a password, and
    logs are kept."""
    text = _TYPED.sub(lambda m: f"type ({len(m[1])} characters)", text)
    return _TYPED_BARE.sub(lambda m: f"{m[1]}type ({len(m[2])} characters)", text)


def format_action(a: Action) -> str:
    """Inverse of parse_line (used in transcripts, tests and the speculator)."""
    k = a.kind
    if k in (ActionKind.CLICK, ActionKind.DOUBLE_CLICK, ActionKind.RIGHT_CLICK, ActionKind.MOVE):
        return f"{k.value} {format_target(a.target)}"  # type: ignore[arg-type]
    if k == ActionKind.DRAG:
        return f"drag {format_target(a.target)} to {format_target(a.to)}"  # type: ignore[arg-type]
    if k == ActionKind.SCROLL and a.direction == "to":
        return f"scroll to {format_target(a.target) if a.target else json.dumps(a.text, ensure_ascii=False)}"
    if k == ActionKind.SCROLL:
        s = f"scroll {a.direction} {a.amount}"
        return s + (f" on {format_target(a.target)}" if a.target else "")
    if k == ActionKind.TYPE:
        s = f"type {json.dumps(a.text)}"
        return s + (f" into {format_target(a.target)}" if a.target else "")
    if k == ActionKind.KEY:
        return f"key {a.text}"
    if k == ActionKind.OPEN:
        return f"open {json.dumps(a.text)}"
    if k == ActionKind.QUIT:
        return f"quit {json.dumps(a.text)}" if a.text else "quit"
    if k == ActionKind.VOLUME:
        return f"set_volume {a.direction or a.amount}" + (f" {a.amount}" if a.direction in ("up", "down") else "")
    if k == ActionKind.PLAYBACK:
        return f"playback {a.text}"
    if k == ActionKind.SCREENSHOT:
        part = " to ".join(format_target(t) for t in (a.target, a.to) if t is not None)
        return " ".join(["screenshot", *([json.dumps(a.text)] if a.text else []), *([part] if part else [])])
    if k == ActionKind.SHOW:
        return f"show {format_target(a.target)} {json.dumps(a.text)}" if a.target else f"show {json.dumps(a.text)}"
    if k == ActionKind.FIND:
        return f"find {json.dumps(a.text)}"
    if k in (ActionKind.FACES, ActionKind.IGNORE):
        return k.value
    if k in (ActionKind.REMEMBER, ActionKind.FORGET):
        return f"{k.value} {json.dumps(a.text)}"
    if k == ActionKind.WINDOW:
        if a.target is not None:
            return f"window {a.shape} {format_target(a.target)}"
        return f"window {a.shape}" + (f" {json.dumps(a.text)}" if a.text else "")
    if k == ActionKind.CANVAS:
        if a.shape == "clear":
            return f"canvas clear {a.name}".strip()
        if a.shape == "update":
            return f"canvas update {json.dumps(a.text)}"
        at = f" at {format_target(a.target)}" if a.target is not None else ""
        return f"canvas {a.name}{at}{' keep' if a.keep else ''} {json.dumps(a.text)}"
    if k == ActionKind.DRAW:
        if a.shape == "clear":
            return "draw clear all" if a.name == "all" else "draw clear"
        parts = ["draw", a.shape]
        if a.shape == "line":
            parts += [format_target(Target(point=pt)) for pt in a.points]
        elif a.target is not None:
            parts.append(format_target(a.target))
            if a.to is not None:
                parts += ["to", format_target(a.to)]
        if a.text:
            parts.append(json.dumps(a.text))
        if a.colour:
            parts.append(a.colour)
        return " ".join(parts)
    if k == ActionKind.WAIT:
        return f"wait {a.amount}"
    return f"{k.value} {json.dumps(a.text)}"


_INVOKE = re.compile(r"<\s*invoke\s+name\s*=\s*[\"']?([\w-]+)[\"']?\s*>", re.IGNORECASE)
_PARAM = re.compile(
    r"<\s*parameter\s+name\s*=\s*[\"']?([\w-]+)[\"']?\s*>(.*?)(?:<\s*/\s*parameter\s*>|(?=<\s*parameter\b)|\Z)",
    re.IGNORECASE | re.DOTALL)
_INVOKE_END = re.compile(r"<\s*/\s*invoke\s*>", re.IGNORECASE)
_WRAPPER = re.compile(r"^\s*<\s*/?\s*(?:antml:)?function_calls\s*>\s*$", re.IGNORECASE)
_TEXT_VERBS = {"type", "say", "ask", "done", "find", "open", "quit", "show", "remember", "forget", "screenshot"}
_CALL_VERBS = _TEXT_VERBS | {"click", "double_click", "doubleclick", "right_click", "rightclick", "move",
                             "hover", "drag", "scroll", "key", "wait", "draw", "faces", "window"}  # (canvas is a block, never a tool call)


class ToolCallSalvage:
    """Models trained on tool calls sometimes answer in that syntax instead of plain lines:

        <invoke name="click">
        <parameter name="target">#e12</parameter>
        </invoke>

    Seen in about one planner call in ten with a real model; stripping the tags left "#e12"
    with the verb gone and the whole answer was wasted. `feed` takes each streamed line and
    returns the lines to act on: ordinary lines pass through, a tool call comes out as one
    protocol line ("click #e12") when it closes."""

    def __init__(self) -> None:
        self._verb = ""
        self._body: list[str] = []  # the lines of the call being read
        self.empty = 0  # calls that carried nothing

    def feed(self, line: str) -> list[str]:
        if _WRAPPER.match(line):
            return []
        out: list[str] = []
        m = _INVOKE.search(line)
        if m:
            out += self.flush()  # a new call starts: the previous one is complete
            verb = m.group(1).lower().replace("-", "_")
            line = line[m.end():]
            if verb not in _CALL_VERBS:  # e.g. <invoke name="x">// screenshot: keep what follows
                return [*out, line] if line.strip() else out
            self._verb = verb
        if not self._verb:
            return [*out, line]
        self._body.append(line)  # a value may sit on its own line, or run over several
        if _INVOKE_END.search(line):
            out += self.flush()
        return out

    def flush(self) -> list[str]:
        """The call collected so far as a protocol line (at the end of the stream too)."""
        verb, body = self._verb, _INVOKE_END.sub("", "\n".join(self._body))
        self._verb, self._body = "", []
        if not verb:
            return []
        values = [v for v in (p.group(2).strip() for p in _PARAM.finditer(body)) if v]
        if not values and body.strip() and "<" not in body:
            values = [body.strip()]  # <invoke name="open">Calculator</invoke>
        if not values and verb not in ("faces",):
            self.empty += 1  # <invoke name="open"></invoke>: seen repeated dozens of times in one answer
            return []
        targets = [v for v in values if v[:1] in "#@"]
        texts = [v for v in values if v[:1] not in "#@"]
        if verb in _TEXT_VERBS and texts:
            text = texts[0]
            if not (len(text) >= 2 and text[0] == '"' and text[-1] == '"'):
                text = json.dumps(text)
            if verb == "type":
                return [f"type {text}" + (f" into {targets[0]}" if targets else "")]
            if verb == "show":
                return [f"show {targets[0]} {text}" if targets else f"show {text}"]
            if verb == "screenshot" and targets:
                return [f"screenshot {text} {' to '.join(targets[:2])}"]
            return [f"{verb} {text}"]
        if verb == "drag" and len(targets) >= 2:
            return [f"drag {targets[0]} to {targets[1]}"]
        return [" ".join([verb, *values])]


class LineAssembler:
    """Feed streamed text chunks; get complete lines as soon as each newline arrives."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, chunk: str) -> list[str]:
        self._buf += chunk
        *lines, self._buf = self._buf.split("\n")
        return lines

    def flush(self) -> list[str]:
        rest, self._buf = self._buf, ""
        return [rest] if rest.strip() else []
