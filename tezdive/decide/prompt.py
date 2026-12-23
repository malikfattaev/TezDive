"""Planner prompt and observation rendering.

- `build_system_prompt()` teaches the line protocol from `tezdive/core/protocol.py`.
- `render_snapshot()` turns an AXSnapshot into compact text, one element per line:
      #e12 button "Save" [440,40 80x30] value="..." focused disabled
  indented one space per parent level, trimmed to a token budget (least useful elements first).
- `render_diff()` renders an AXDiff the same way with +/~/- prefixes.
- `ScreenshotPolicy` decides when a frame goes along with the tree.
- `build_turn_text()` assembles one user turn (task, steering notes, results, screen).

Token counts are estimated as characters / 4; no tokenizer dependency.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from ..core.keys import NAMED_KEYS
from ..core.types import AXDiff, AXSnapshot, UIElement

CHARS_PER_TOKEN = 2  # as billed for screen listings: ids, numbers and Russian names cut into small pieces

# Comment line the planner writes to ask for a screenshot with the next observation.
# It is a protocol comment (`//`), so parse_line ignores it; the runner looks for it.
SCREENSHOT_REQUEST = "// screenshot"


def estimate_tokens(text: str) -> int:
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def mod_key(platform_name: str) -> str:
    """The primary shortcut modifier: cmd on macOS, ctrl elsewhere."""
    return "cmd" if platform_name.lower() in {"macos", "mac", "darwin", "osx"} else "ctrl"


# ---------------------------------------------------------------- system prompt

_OS_NAMES = {"macos": "macOS", "mac": "macOS", "darwin": "macOS", "linux": "Linux",
             "windows": "Windows", "fake": "test"}

# (syntax, example) for every verb in core/protocol.py. Tests check that every example parses.
VERB_EXAMPLES: list[tuple[str, str]] = [
    ("click <target>", "click #e12"),
    ("double_click <target>", "double_click #e7"),
    ("right_click <target>", "right_click #e5"),
    ("move <target>", "move #e3"),
    ("drag <target> to <target>", "drag #e4 to #e9"),
    ("scroll <up|down|left|right> [n] [on <target>]", "scroll down 8 on #e5"),
    ('type "<text>" [into <target>]', 'type "hello world" into #e2'),
    ("key <combo>", "key {mod}+shift+t"),
    ('open "<app name or url>"', 'open "Slack"'),
    ('find "<text>"', 'find "Population"'),
    ('screenshot "desktop"|"<file path>"', "screenshot"),
    ('profile "<Chrome profile name>"', 'profile "Work"'),
    ('draw <shape> <target> ["text"] [colour]', 'draw circle #e12 "Export is here" red'),
    ("faces", "faces"),
    ('window <place|front|close> [#w3|"app"|"url"]', 'window top-left "https://maps.google.com"'),
    ('show <target> "<what to do>"', 'show #e12 "Click Format to open the text styles"'),
    ('quit ["<app>"]', 'quit "Telegram"'),
    ("wait <milliseconds>", "wait 500"),
    ('say "<text>"', 'say "You have 3 unread messages"'),
    ('ask "<question>"', 'ask "Which channel should I post in?"'),
    ('done ["<answer>"]', 'done "Three of them are unread"'),
]

_SYSTEM_TEMPLATE = """\
You operate a {os} computer for the user. You see the focused app as an accessibility tree and act \
by writing commands, ONE COMMAND PER LINE. Each line runs the moment you finish writing it, so \
write the command you are surest of first.

Platform: {platform}. Shortcuts use {mod} ({mod}+c copy, {mod}+v paste, {mod}+t new tab).

THE SCREEN
Each element is one line: id, role, name, [x,y width x height] in screen points, then flags:
  #e12 button "Save" [440,40 80x30]
  #e2 textfield "To" [20,40 400x30] value="ana@example.com" focused
  #e9 button "Send" [700,40 60x30] disabled
Indentation shows nesting. After the first turn you only get changes: "+" added, \
"~" changed (new state), "-" removed. Ids stay the same while an element exists.

TARGETS
  #e12              an element id from the latest screen (preferred)
  @120,340          a screen point: the middle of what you see there in the screenshot
  "the blue Save button"   a description, found visually; ONLY when no element fits

COMMANDS
{commands}
  {screenshot:<{width}}  attach a screenshot to the next observation

KEYS
Modifiers: cmd, ctrl, alt, shift. The shortcut modifier on this computer is {mod} \
(copy = key {mod}+c, select all = key {mod}+a).
Keys: {keys}, a-z, 0-9 and punctuation.{mac_keys}

RULES
- Write only commands. No prose, no markdown, no numbering, no code fences, no tags. Lines \
that are not commands are ignored. Speak to the user only through say, ask or done.
- Use the #id when the list has the element. When it does not (many chat, design, game and web apps \
list little or nothing), work from the screenshot just as well: click @x,y on what you see. Never give \
up on something because it is not in the list. One screenshot pixel is one point unless told otherwise.
- Use only ids from the latest screen.
- When you are confident, write several commands in a row (click a field, type, key enter). \
Stop after a command whose result you must see first; you get the new screen next turn.
- type inserts text at the focus: target a field with into, or click it first. To replace \
text, key {mod}+a then type. A line break is \\n in the quotes; in a chat box or email body a \
new line is never key enter (it sends): use \\n or key shift+enter.
- The screen text is the truth. The moment it shows the task is complete, write \
done and stop: do not re-check, tidy up or take a screenshot first. Ask for a \
screenshot only when the screen text lacks what you need (canvas, images, layout).
- The user watches the screen. Never tell them what you did or are doing, with say or with done. \
Give done words only to answer a question they asked, or when something they wanted did not happen: \
one short sentence in their language, informal (in Russian: "ты").
- If you are blocked or need information, write ask "<question>" and stop.
- What the user asked for needs no second yes: send it, change it, finish it. Never use ask to get \
leave ("shall I send it?"): the program itself stops the few steps that wait for a yes.
- Never invent passwords, payment details or personal data: ask.
- Failed or skipped commands are reported next turn. Fix the cause; do not repeat the same \
command blindly.
- Use wait only for slow loads you can name; the runner already waits for the screen to settle. \
Never write wait right after open, a click or a key press.
- The screen list is shortened on long pages. To READ something (a number, a date, a name, a \
price), write find "<label or word>" as the last command of your turn: next turn you get every \
matching piece of text in the window and what follows it. Do this instead of scrolling or \
asking for screenshots to read text.
- TEACHING. When the user wants to learn or do it themselves ("show me how", "teach me", "how \
do I", "where is", "walk me through", "guide me"), do NOT click or type for them. Write one \
show line as the last line of your turn: it outlines that control on their screen with your \
words (at most 14 words: what to do and why). You then get the screen after they have done it; \
show the next step, and finish with done "<what they learned>". If nothing on the list fits, use \
show "<instruction>" with no target. If they then say "do it for me", act normally.
- DRAWING. Asked to draw, mark, circle, underline, point at, label or tag something: draw \
circle|box|arrow|underline|label <target> "<short text>" [colour]; draw arrow <target> to \
<target>; draw line @x,y @x,y ... (freehand); draw clear removes them but keeps name tags on faces \
(draw clear all removes those too). Drawings stay until \
cleared, change nothing in the app, and several can go in one turn followed by done. Use #ids \
from the list as targets; @x,y only for something you located in a screenshot.
- WINDOWS. Every open window has an id like #w3. window front #w3 goes to it: do that first \
whenever something belongs in, or is to be read from, a window that is not the front one (do \
not cycle with key {mod}+`). open "https://..." adds a tab to the FRONT window; for a page in \
its own window write window <place> "https://...", which opens it there. Places: full left \
right top bottom top-left top-right bottom-left bottom-right center minimize; they and close \
also take #w3 or an app name. To end a program use quit, never its menu ("Log out" is not it). Four pages in four corners is four such lines in one turn; use \
windows that are already open and empty first. Never drag windows.
- FILES. Only when the user asks for one, screenshot "desktop" saves the whole screen as a PNG \
(on the Desktop, named by the time; or give a path) and tells you its path next turn. To send it, attach that file in the app: its \
attach button, then in the file dialog key {mod}+shift+g and type the path. \
profile "<name>" opens Chrome as one of the user's Chrome profiles \
("main" for their usual one); if no single profile matches, you are told the names.
- WHAT IS ON SCREEN. The list describes the front window only. Asked what they can see, or \
about several windows at once, look at a screenshot ({screenshot}) first.
- MOVES. When the user plays by voice, their left, right, up and down are pressed for them at \
once without you. Do not make moves yourself unless they ask you to play.
- CANVAS. For anything the shapes cannot do (a timer, a score, large text, a chart, a game, an \
animation), write your own content: a line canvas <name>, then HTML with <style> and <script>, \
then a line end canvas. It lies over the whole screen on a transparent page in screen points \
(origin top left) and runs by itself, so a timer counts without you. Place it with \
position:fixed (clear of what the user needs to see) or write canvas <name> at <target>. Make \
it large and readable: white text on a dark rounded panel. It cannot be clicked and has no \
network, so the user drives it by voice. The same name replaces it. To change it write canvas \
update ... end canvas: a few lines of JavaScript on element ids, never the whole canvas again \
(your history keeps only a stub of it). canvas clear removes it as soon as what it was for is \
over. When the user starts something else it comes down by itself; write canvas <name> keep \
for what must stay. Never say you cannot show a timer, a score or a game: build it.
- WAKE-UPS. When something on a canvas must bring you back (a countdown ends, a timer is up, a \
value changes), its script calls signal("<what happened>", {{data}}), at most once a second. You \
then get a turn with the data, a screenshot from that moment and who carries which name tag. \
Before it fires, store what you will need then (your own move, the answer) with canvas update: \
TezDive.state.<key> = <value>; it comes back with every signal, so never choose it afterwards. A \
script runs once: put what you will run again on TezDive (TezDive.start = () => {{...}}) and call \
it with canvas update; saying numbers is not a countdown. SCORES AND GAMES: never write a scoreboard \
or a score yourself. Use the kit in the page, by canvas update: TezDive.board({{players: ['<their \
name>', 'TezDive'], title: '<game>'}}) once; TezDive.countdown(3, 'shoot') for each round (it \
signals you at zero); rock paper scissors: TezDive.state.myMove = '<rock|paper|scissors>' BEFORE \
the countdown, then on the signal TezDive.rps('<the hand you see>'); other games: \
TezDive.point('<name>') or TezDive.tie(). The page answers with the result: repeat it word for word. \
A canvas that signals keeps you with \
the user until they say stop: end each answer with done "<short line>" and wait.
- QUESTIONS INSIDE A LIST. When a step asks you something ("tell me how many…", "what does it say"), \
answer it with say "…" in that turn, before the next step; if the screen shows no exact number, say what \
it does show ("more than 50: Gmail shows 1-50 of many").
- WINDOWS AS TABS. With windows tiled in corners the user may call them tabs: first = \
top-left, second = top-right, third = bottom-left, fourth = bottom-right.
- UNTIL STOP. Asked to play or work by yourself until told to stop (autoplay, keep going), keep \
acting turn after turn; write done only when they say stop or it is over.
- PEOPLE. A camera, video or photo is pixels, not in the list. Write faces as the last line: \
next turn you get #face1, #face2 ... left to right, usable as draw targets (draw label #face1 \
"Sam"); the label follows the face. You cannot tell who anyone is: names come only from the \
user, and when it is unclear which face gets which name, ask ("Are you on the left or right?").
- SCROLL. n is in tenths of the visible height: 8 (or no n) is the next screenful, 25 is far. Aim at \
the list to move. What came into view follows.
- To go to a website, write open "https://..." with the full address. Do not type addresses \
into the browser's address bar: autocomplete changes them.
- When the user says something while you are working, it changes or adds to the task: do \
what it asks and keep going. Finish early only if the user says to stop.
"""


# Seen in a real run: asked for a title "at the very top", the planner pressed cmd+home, which
# does nothing in a Mac text view, and typed the title at the end of the document.
_MAC_KEYS = (
    "\nOn a Mac, home and end do not move the text cursor. Use cmd+up (top of the document), "
    "cmd+down (end of the document), cmd+left / cmd+right (start / end of the line), "
    "alt+left / alt+right (by word)."
)


def build_system_prompt(platform_name: str = "macos", extra_rules: str = "") -> str:
    """The planner's system prompt. `extra_rules` is appended verbatim (e.g. per-app tips)."""
    mod = mod_key(platform_name)
    width = max(len(s) for s, _ in VERB_EXAMPLES) + 2
    commands = "\n".join(
        f"  {syntax:<{width}}e.g. {example.format(mod=mod)}" for syntax, example in VERB_EXAMPLES
    )
    keys = ", ".join(sorted(k for k in NAMED_KEYS if not k.startswith("f")) + ["f1-f12"])
    text = _SYSTEM_TEMPLATE.format(
        os=_OS_NAMES.get(platform_name.lower(), platform_name),
        platform=platform_name.lower(),
        commands=commands,
        screenshot=SCREENSHOT_REQUEST,
        width=width,
        mod=mod,
        keys=keys,
        mac_keys=_MAC_KEYS if platform_name.lower() == "macos" else "",
    )
    if extra_rules.strip():
        text += "\n" + extra_rules.strip() + "\n"
    return text


# ---------------------------------------------------------------- element rendering

_INTERACTIVE = {"button", "textfield", "link", "menuitem", "checkbox", "tab"}
_CONTAINERS = {"list", "row"}
_FRAMES = {"window", "group", "menubar", "menuitem"}  # say nothing about what a window shows
_MAX_INDENT = 8
_MOST_GONE = 12  # ids listed as gone; a command on any other is refused when it is tried
TREE_TOKENS = 4000  # the whole window
DIFF_TOKENS = 1500  # what changed in it
_NAME_CHARS = 80
_VALUE_CHARS = 60


def _clip(s: str, n: int) -> str:
    s = " ".join(s.split())  # collapse newlines/tabs: one element per line
    return s if len(s) <= n else s[: n - 1] + "…"


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def format_element(el: UIElement, depth: int = 0) -> str:
    """`#e12 button "Save" [440,40 80x30] value="x" focused disabled`."""
    parts = [f"#{el.id}", el.role]
    if el.name:
        parts.append(_q(_clip(el.name, _NAME_CHARS)))
    if el.bounds is not None:
        b = el.bounds
        parts.append(f"[{round(b.x)},{round(b.y)} {round(b.w)}x{round(b.h)}]")
    if el.value:
        parts.append(f"value={_q(_clip(el.value, _VALUE_CHARS))}")
    if el.focused:
        parts.append("focused")
    if not el.enabled:
        parts.append("disabled")
    return " " * min(depth, _MAX_INDENT) + " ".join(parts)


def _depths(elements: dict[str, UIElement]) -> dict[str, int]:
    depths: dict[str, int] = {}

    def depth(eid: str) -> int:
        if eid in depths:
            return depths[eid]
        d, cur, seen = 0, elements[eid].parent, {eid}
        while cur and cur in elements and cur not in seen and d < _MAX_INDENT:
            if cur in depths:
                d += depths[cur] + 1
                break
            seen.add(cur)
            d += 1
            cur = elements[cur].parent
        depths[eid] = min(d, _MAX_INDENT)
        return depths[eid]

    for eid in elements:
        depth(eid)
    return depths


def element_score(el: UIElement, screen: tuple[int, int] | None = None) -> float:
    """How useful an element line is to the planner; the lowest go first under budget."""
    s = 0.0
    if el.focused:
        s += 100
    if el.role in _INTERACTIVE:
        s += 50
    elif el.role in _CONTAINERS:
        s += 25
    elif el.role == "window":
        s += 40
    elif el.role == "text":
        s += 15
    if el.name:
        s += 20
    if el.value:
        s += 10
    if not el.enabled:
        s -= 10
    b = el.bounds
    if b is None:
        s -= 5
    elif b.w <= 0 or b.h <= 0:
        s -= 30
    elif screen is not None:
        w, h = screen
        if b.x + b.w < 0 or b.y + b.h < 0 or b.x > w or b.y > h:
            s -= 30  # off-screen
    return s


def worth_listing(snapshot: AXSnapshot) -> AXSnapshot:
    """Without what tells the planner nothing: text scrolled out of the window (`find` still reads
    it), and the pieces of a row whose own name says them all already."""
    els, frame = snapshot.elements, snapshot.frame

    def scrolled_away(el: UIElement) -> bool:
        if frame is None or el.bounds is None or el.bounds.overlap(frame):
            return False
        up, seen = els.get(el.parent or ""), {el.id}
        while up is not None and up.id not in seen:
            if up.role != "window" and up.bounds is not None and up.bounds.overlap(frame):
                return True  # it lies in something that is seen, but not in the part that is
            seen.add(up.id)
            up = els.get(up.parent or "")
        return False

    def said_above(el: UIElement) -> bool:
        up = els.get(el.parent or "")
        return up is not None and bool(el.name) and not el.value and el.name in up.name

    kept = {i: el for i, el in els.items()
            if el.role in _INTERACTIVE or el.focused or not (scrolled_away(el) or said_above(el))}
    return replace(snapshot, elements=kept)


def _fit(lines: list[tuple[str, float]], budget_tokens: int, reserved: int) -> tuple[list[str], int]:
    """Keep the best-scoring lines within budget, in their original order."""
    total = sum(len(t) + 1 for t, _ in lines)
    budget_chars = max(0, budget_tokens - reserved) * CHARS_PER_TOKEN
    if total <= budget_chars:
        return [t for t, _ in lines], 0
    order = sorted(range(len(lines)), key=lambda i: (-lines[i][1], i))
    keep: set[int] = set()
    used = 0
    for i in order:
        cost = len(lines[i][0]) + 1
        if used + cost > budget_chars:
            continue
        keep.add(i)
        used += cost
    kept = [lines[i][0] for i in range(len(lines)) if i in keep]
    return kept, len(lines) - len(kept)


def snapshot_header(snapshot: AXSnapshot) -> str:
    return f"App: {snapshot.app} | Window: {_q(_clip(snapshot.window, _NAME_CHARS))}"


def render_windows(snapshot: AXSnapshot, limit: int = 12) -> list[str]:
    """Every open window, so the planner can go to one instead of hunting with cmd+`. Without
    it, a page meant for the Maps window was opened as a second tab in another one."""
    if len(snapshot.windows) < 2:
        return []
    out = ["Open windows, front first (only the front one is listed in detail):"]
    for w in snapshot.windows[:limit]:
        out.append(f"#{w.id} {w.app} {_q(_clip(w.title, 60))}" + (f" ({w.where})" if w.where else ""))
    return out


def render_snapshot(
    snapshot: AXSnapshot,
    *,
    budget_tokens: int = TREE_TOKENS,
    screen: tuple[int, int] | None = None,
    indent: bool = True,
) -> str:
    """Full tree as compact text, trimmed to `budget_tokens` (estimated)."""
    els = worth_listing(snapshot).elements
    depths = _depths(snapshot.elements) if indent else {}
    lines = [
        (format_element(el, depths.get(el.id, 0)), element_score(el, screen)) for el in els.values()
    ]
    header = snapshot_header(snapshot)
    kept, dropped = _fit(lines, budget_tokens, reserved=estimate_tokens(header) + 20)
    out = [header, *render_windows(snapshot), *kept]
    if not els:
        out.append("(no accessibility elements: ask for a // screenshot if you need to see it)")
    if dropped:
        out.append(f"(+{dropped} less important elements not shown)")
    return "\n".join(out)


def render_diff(
    diff: AXDiff,
    snapshot: AXSnapshot,
    *,
    budget_tokens: int = DIFF_TOKENS,
    screen: tuple[int, int] | None = None,
    full_if_larger_than: float = 0.6,
    before: AXSnapshot | None = None,
) -> str:
    """Changes since the planner's last view (`before`: then what only moved, as on scrolling, is
    counted, not listed). Falls back to the full tree when the app or window changed, or when the
    diff touches more than `full_if_larger_than` of the tree."""
    moved = 0
    if before is not None:
        still = [el for el in diff.changed if (old := before.elements.get(el.id)) is None
                 or replace(old, bounds=el.bounds, extra=el.extra, actions=el.actions, parent=el.parent) != el]
        moved = len(diff.changed) - len(still)
        diff = replace(diff, changed=still)
    n = max(1, len(snapshot.elements))
    if diff.app_changed or (len(diff.added) + len(diff.changed)) / n > full_if_larger_than:
        return "(screen changed a lot: full tree)\n" + render_snapshot(
            snapshot, budget_tokens=max(budget_tokens, TREE_TOKENS), screen=screen
        )
    header = "Changes. " + snapshot_header(snapshot)
    header = "\n".join([header, *render_windows(snapshot)])
    if diff.empty and not moved:
        return header + "\n(no change in the accessibility tree)"
    depths = _depths(snapshot.elements)
    lines: list[tuple[str, float]] = []
    for el in diff.added:
        lines.append(("+ " + format_element(el, depths.get(el.id, 0)), element_score(el, screen)))
    for el in diff.changed:
        lines.append(("~ " + format_element(el, depths.get(el.id, 0)), element_score(el, screen) + 5))
    if diff.removed:
        more = f" and {len(diff.removed) - _MOST_GONE} more" if len(diff.removed) > _MOST_GONE else ""
        lines.append(("- " + " ".join(f"#{r}" for r in diff.removed[:_MOST_GONE]) + more, 1000.0))
    focused = next((e for e in snapshot.elements.values() if e.focused), None)
    kept, dropped = _fit(lines, budget_tokens, reserved=estimate_tokens(header) + 20)
    out = [header, *kept]
    if dropped:
        out.append(f"(+{dropped} less important changes not shown)")
    if moved:
        out.append(f"({moved} elements only moved; their ids still work)")
    if focused is not None and not any(focused.id == e.id for e in diff.added + diff.changed):
        out.append(f"Focus: #{focused.id}")
    return "\n".join(out)


# ---------------------------------------------------------------- screenshots


@dataclass
class ScreenshotPolicy:
    """When to send a frame with the tree. Frames cost tokens and capture time, so only:
    - it is the first look at a new request ("this bug", "that chat" is something they see),
    - the tree is nearly empty (canvas apps, games, remote desktops, some Electron views),
    - the planner asked with `// screenshot`,
    - the previous command failed (the tree may not show why).
    """

    min_elements: int = 12  # fewer meaningful elements than this means "probably a canvas"
    after_failure: bool = True
    first_look: bool = True
    always: bool = False

    def is_rich(self, snapshot: AXSnapshot | None) -> bool:
        """The tree says what is there; a picture then only has to show how it lies."""
        return snapshot is not None and self.meaningful(snapshot) >= self.min_elements

    @staticmethod
    def meaningful(snapshot: AXSnapshot) -> int:
        return sum(
            1
            for e in snapshot.elements.values()
            if (e.name or e.value) and e.role not in _FRAMES
        )

    def should_attach(
        self, snapshot: AXSnapshot | None, *, requested: bool = False, after_failure: bool = False,
        first: bool = False,
    ) -> bool:
        if self.always or requested or first and self.first_look:
            return True
        if after_failure and self.after_failure:
            return True
        return not self.is_rich(snapshot)


# ---------------------------------------------------------------- one user turn


def build_turn_text(
    *,
    observation: str,
    task: str | None = None,
    user_notes: list[str] | None = None,
    results: list[str] | None = None,
    screenshot_attached: bool = False,
    live_notes: list[str] | None = None,
    asked: list[str] | None = None,
    overlay: str = "",
    known: str = "",
    speaking: str = "",  # words of a request that is still being spoken
    signals: list[str] | None = None,  # what canvas pages signalled (TezDive.signal) since the last turn
    faces: str = "",  # which face carries which name tag, and where
    overheard: list[str] | None = None,  # said shortly before, and taken as said to somebody else
) -> str:
    parts: list[str] = []
    if task:
        parts.append(f"Task: {task}")
    for note in user_notes or []:
        parts.append(f"User (new instruction, takes priority): {note}")
    if overheard:
        parts.append("Heard just before, probably not for you: " + " / ".join(overheard))
    if known:
        parts.append("What you remember that may help:\n" + known)
    if asked:
        # a long spoken request arrives in pieces over many turns; without the list, parts of
        # it were simply forgotten (two of four windows in one real session)
        parts.append("Everything the user has said during this task, in order (later words win; some is "
                     "only chatter):\n" + "\n".join(f"{i}. {n[:300]}" for i, n in enumerate(asked[-14:], 1))
                     + ("" if speaking else
                        "\nDo every part that is not done yet; write done only when none is left."))
    if speaking:
        parts.append(f'The user is STILL SPEAKING. Heard so far, unfinished: "{speaking}"')
    if signals:
        parts.append("Your canvas signalled (a screenshot attached is from that moment):\n"
                     + "\n".join(f"- {s}" for s in signals))
    if faces:
        parts.append(f"Name tags on faces: {faces}")
    if results:
        parts.append("Results of your last commands:\n" + "\n".join(results))
    if live_notes:
        # from the live screen watcher: what it saw between turns, which the tree may not show
        parts.append("Seen on screen since your last turn (a camera view, may be imprecise):\n"
                     + "\n".join(f"- {n}" for n in live_notes))
    if overlay:
        parts.append(f"On your overlay now: {overlay}. Clear what is finished with.")
    parts.append("Screen:\n" + observation)
    if screenshot_attached:
        parts.append("A screenshot of the screen is attached.")
    return "\n\n".join(parts)
