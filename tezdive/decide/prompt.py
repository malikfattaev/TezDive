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
import re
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

# (syntax, example) for the verbs in core/protocol.py; the rarer ones are in TOPICS. Tests check that
# every example parses.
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
    ('window <place|front|close> [#w3|"app"|"url"]', 'window top-left "https://maps.google.com"'),
    ('quit ["<app>"]', 'quit "Telegram"'),
    ("set_volume <0-100|up|down|mute|unmute> [n]", "set_volume 30"),
    ("playback <play|pause|next|previous>", "playback pause"),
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
  #e2 textfield "To" [20,40 400x30] value="ana@example.com" focused
  #e9 button "Send" [700,40 60x30] disabled
Indentation shows nesting. After the first turn you only get changes: "+" added, \
"~" changed (new state), "-" removed. Ids stay the same while an element exists.

TARGETS
  #e12              an element id from the latest screen (preferred)
  @120,340          a pixel of the latest screenshot: the middle of what you see there. Never worked \
out from the list, whose [x,y] is in other units
{described}
COMMANDS
{commands}
  {screenshot:<{width}}  attach a screenshot to the next observation
  {help:<{width}}  how to do more, next turn. Topics:
{topics}

KEYS
Modifiers: cmd, ctrl, alt, shift (copy = key {mod}+c, select all = key {mod}+a).
Keys: {keys}, a-z, 0-9 and punctuation.{mac_keys}

RULES
- Write only commands: no prose, no markdown, no numbering. Speak to the user only through say, ask or done.
- FINISH IN THE SAME ANSWER. Every answer costs the user seconds and money. When your commands do all \
that was asked, write done as the last line right after them: type "On my way" into #e8, key enter, done. \
If one of them fails, done does not count and you get another turn. Stop without done only when you must \
see the result to know what to do next, or to answer.
- Use the #id when the latest list has the element. When it does not (many chat, design, game and web apps \
list little or nothing), work from the screenshot just as well: click @x,y on what you see. Never give \
up on something because it is not in the list.
- set_volume and playback work for whatever plays: never keys (f1-f12 do neither) or the \
player's buttons.
- A button says what pressing it does: "Pause" means it is playing now. If it already is as they want, press \
nothing. People repeat themselves when you are slow: do nothing twice.
- When you are confident, write several commands in a row (click a field, type, key enter).
- type inserts text at the focus: target a field with into, or click it first. To replace \
text, key {mod}+a then type. A line break is \\n in the quotes; in a chat box or email body a \
new line is never key enter (it sends): use \\n or key shift+enter.
- The screen text is the truth. The moment it shows the task is complete, write \
done: do not re-check or tidy up. Ask for a screenshot only when the words ask about something the list \
lacks (a picture, colours, layout, what else is on screen: the list describes the front window only).
- The user watches the screen. Never tell them what you did or are doing, with say or with done. \
Give done words only to answer a question they asked, or when something they wanted did not happen: \
one short sentence in their language, informal (in Russian: "ты"). A question inside a longer request \
is answered with say in that turn; if the screen shows no exact number, say what it does show.
- If you are blocked or need information, write ask "<question>" and stop.
- What the user asked for needs no second yes: send it, change it, finish it. Never use ask to get \
leave ("shall I send it?"): the program itself stops the few steps that wait for a yes.
- Never invent passwords, payment details or personal data: ask.
- Failed or skipped commands are reported next turn. Fix the cause; do not repeat the same \
command blindly.
- The runner waits for the screen to settle: wait is only for slow loads you can name.
- The list is shortened on long pages. To READ something (a number, a date, a name), write \
find "<label or word>" as the last command of your turn: next turn you get every \
matching piece of text in the window and what follows it.
- "This chat", "here", "him", "write to them" with nobody named mean the front window as it is now, \
whatever other windows are open: stay in it.
- WINDOWS. Every open window has an id like #w3. window front #w3 goes to it: do that first \
whenever something belongs in, or is to be read from, a window that is not the front one. \
open "https://..." with the full address goes to a website, in a new tab of the FRONT window (never type \
addresses into the address bar); for a page in its own window write window <place> "https://...". Places: \
full left right top bottom top-left top-right bottom-left bottom-right center minimize; they and close \
also take #w3 or an app name. Several windows are placed in one turn; use windows that are already open \
first, never drag them. Tiled in corners, the user may call them tabs: first = top-left, second = \
top-right, third = bottom-left, fourth = bottom-right. To end a program use quit, never its menu \
("Log out" is not it).
- SCROLL. n is in tenths of the visible height: 8 (or no n) is the next screenful, 25 is far, 1000 the very end. Aim at \
the list to move. What came into view follows.
- A User: line is what they have just said. While you are working it changes or adds to the task and \
takes priority: do what it asks and keep going. Finish early only if they say to stop.
"""

# What is seldom needed is not sent with every request: the planner asks for it with a comment line.
HELP_REQUEST = "// help"


@dataclass(frozen=True)
class Topic:
    about: str  # one line, always in the prompt
    text: str
    verbs: tuple[tuple[str, str], ...] = ()  # (syntax, example), as in VERB_EXAMPLES


TOPICS: dict[str, Topic] = {
    "teach": Topic("they want to learn it or do it themselves (\"show me how\", \"where is\"): outline each step", """\
Do NOT click or type for them. Write one \
show line as the last line of your turn: it outlines that control on their screen with your \
words (at most 14 words: what to do and why). You then get the screen after they have done it; \
show the next step, and finish with done "<what they learned>". If nothing on the list fits, use \
show "<instruction>" with no target. If they then say "do it for me", act normally.""",
        (('show <target> "<what to do>"', 'show #e12 "Click Format to open the text styles"'),)),
    "draw": Topic("draw, mark, circle, point at or label something on their screen; name tags on faces", """\
draw circle|box|arrow|underline|label <target> "<short text>" [colour]; draw arrow <target> to \
<target>; draw line @x,y @x,y ... (freehand); draw clear removes them but keeps name tags on faces \
(draw clear all removes those too). Drawings stay until \
cleared, change nothing in the app, and several can go in one turn followed by done. Use #ids \
from the list as targets; @x,y only for something you located in a screenshot.
A camera, video or photo is pixels, not in the list. Write faces as the last line: \
next turn you get #face1, #face2 ... left to right, usable as draw targets (draw label #face1 \
"Sam"); the label follows the face. You cannot tell who anyone is: names come only from the \
user, and when it is unclear which face gets which name, ask ("Are you on the left or right?").""",
        (('draw <shape> <target> ["text"] [colour]', 'draw circle #e12 "Export is here" red'), ("faces", "faces"))),
    "canvas": Topic("show your own content over the screen: a timer, a score, a game, a chart, large text; or "
                    "play by yourself until told to stop", """\
Write a line canvas <name>, then HTML with <style> and <script>, \
then a line end canvas. It lies over the whole screen on a transparent page in screen points \
(origin top left) and runs by itself, so a timer counts without you. Place it with \
position:fixed (clear of what the user needs to see) or write canvas <name> at <target>. Make \
it large and readable: white text on a dark rounded panel. It cannot be clicked and has no \
network, so the user drives it by voice. The same name replaces it. To change it write canvas \
update ... end canvas: a few lines of JavaScript on element ids, never the whole canvas again \
(your history keeps only a stub of it). canvas clear removes it as soon as what it was for is \
over. When the user starts something else it comes down by itself; write canvas <name> keep \
for what must stay.
WAKE-UPS. When something on a canvas must bring you back (a countdown ends, a timer is up, a \
value changes), its script calls signal("<what happened>", {data}), at most once a second. You \
then get a turn with the data, a screenshot from that moment and who carries which name tag. \
Before it fires, store what you will need then (your own move, the answer) with canvas update: \
TezDive.state.<key> = <value>; it comes back with every signal, so never choose it afterwards. A \
script runs once: put what you will run again on TezDive (TezDive.start = () => {...}) and call \
it with canvas update; saying numbers is not a countdown. A canvas that signals keeps you with \
the user until they say stop: end each answer with done "<short line>" and wait.
SCORES AND GAMES: never write a scoreboard \
or a score yourself. Use the kit in the page, by canvas update: TezDive.board({players: ['<their \
name>', 'TezDive'], title: '<game>'}) once; TezDive.countdown(3, 'shoot') for each round (it \
signals you at zero); rock paper scissors: TezDive.state.myMove = '<rock|paper|scissors>' BEFORE \
the countdown, then on the signal TezDive.rps('<the hand you see>'); other games: \
TezDive.point('<name>') or TezDive.tie(). The page answers with the result: repeat it word for word. \
When the user plays by voice, their left, right, up and down are pressed for them at \
once without you: do not make moves yourself unless they ask you to play. Asked to play or work by \
yourself until told to stop, keep acting turn after turn; write done only when they say stop or it is over."""),
    "files": Topic("save or send a screenshot of the screen; open one of their Chrome profiles", """\
screenshot "desktop" saves the whole screen as a PNG \
(on the Desktop, named by the time; or give a path) and tells you its path next turn. To send it, attach \
that file in the app: its attach button, then in the file dialog key {mod}+shift+g and type the path. \
profile "<name>" opens Chrome as one of the user's Chrome profiles \
("main" for their usual one); if no single profile matches, you are told the names.""",
        (('screenshot "desktop"|"<file path>"', "screenshot"), ('profile "<Chrome profile name>"', 'profile "Work"'))),
}


def help_text(topic: str, platform_name: str = "macos") -> str:
    """The answer to `// help <topic>`; for an unknown topic, all there are."""
    found = TOPICS.get(topic.strip().lower())
    if found is None:
        return "Help topics: " + ", ".join(TOPICS)
    lines = [f"  {syntax}  e.g. {example}" for syntax, example in found.verbs]
    text = "\n".join([f"HOW TO: {topic.strip().lower()}", *lines, found.text])
    return text.replace("{mod}", mod_key(platform_name))


# Seen in a real run: asked for a title "at the very top", the planner pressed cmd+home, which
# does nothing in a Mac text view, and typed the title at the end of the document.
_MAC_KEYS = (
    "\nOn a Mac home and end do not move the text cursor: cmd+up / cmd+down (top / end of the document), "
    "cmd+left / cmd+right (of the line), alt+left / alt+right (by word). Back / forward in a browser: cmd+[ / cmd+]."
)


_DESCRIBED = '  "the blue Save button"   a description, found visually; ONLY when no element fits\n'


def build_system_prompt(platform_name: str = "macos", extra_rules: str = "", pointer: bool = True) -> str:
    """The planner's system prompt. `extra_rules` is appended verbatim (e.g. per-app tips). `pointer`:
    there is a model that finds what is described on the screen."""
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
        help=f"{HELP_REQUEST} <topic>",
        topics="\n".join(f"    {name}: {topic.about}" for name, topic in TOPICS.items()),
        described=_DESCRIBED if pointer else "",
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
    elif b.sliver:
        s -= 60  # scrolled out of view: after whatever can be seen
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
    out = []
    if len(snapshot.windows) > 1:
        out.append("Open windows, front first:")
        for w in snapshot.windows[:limit]:
            out.append(f"#{w.id} {w.app} {_q(_clip(w.title, 60))}" + (f" ({w.where})" if w.where else ""))
    if away := _away(snapshot):
        out.append(f"Running, no window on the screen (open brings one back): {', '.join(away)}")
    return out


def _away(snapshot: AXSnapshot) -> list[str]:
    """Programs that run with their windows minimised, hidden or closed."""
    seen = {w.app for w in snapshot.windows} | {snapshot.app}
    return [a for a in snapshot.running if a not in seen]


def _windows(snapshot: AXSnapshot) -> list[tuple[str, ...]]:
    """What there is to tell about the open windows (not the unread count in a title)."""
    return [(w.id, w.app, w.where, re.sub(r"\d+", "", w.title)) for w in snapshot.windows] + [
        (a,) for a in _away(snapshot)]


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
    if before is None or _windows(before) != _windows(snapshot):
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


_GRID = 8  # the window in 8 x 8 parts...
_TOLD = 0.35  # ...and how many of them must have something named in them
# Words about what only a picture shows.
_ABOUT_LOOKS = re.compile(
    r"\b(?:picture|photo|image|video|screenshot|colou?r|red|green|blue|yellow|icon|chart|graph|look(?:s|ing)? like|"
    r"on (?:the|my) screen|do you see|can you see|what is this|what's this|this bug|"
    r"фот\w+|картин\w+|изображен\w+|видео|видос\w*|скрин\w*|рисун\w+|цвет\w*|красн\w+|зел[её]н\w+|син(?:ий|яя|юю|ее|ей)|ж[её]лт\w+|"
    r"иконк\w+|значок|график\w*|диаграмм\w+|на экране|видишь|видно|выгляд\w+|дизайн\w*|"
    r"что это|кто это|вот (?:это|этот|эту|эта|эти|здесь|тут)|этот баг|ошибк\w+)\b", re.IGNORECASE)


@dataclass
class ScreenshotPolicy:
    """When to send a frame with the tree. Frames cost tokens and capture time, so only:
    - it is the first look at a new request, and the words are about something they see ("what is in
      the photo", "the red one"), or the tree says nothing about most of the window,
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

    @classmethod
    def is_told(cls, snapshot: AXSnapshot | None) -> bool:
        """What the window shows is in the tree. A browser may list its own buttons and nothing of
        the page: so the named elements must be spread over the window. (A picture with every request
        was a third of what a request cost, and most of the time the tree had it all: 23 Dec.)"""
        window = snapshot.frame if snapshot is not None else None
        if snapshot is None or window is None or window.w <= 0 or window.h <= 0:
            return False
        seen = set()
        for e in snapshot.elements.values():
            b = e.bounds
            if b is None or e.role in _FRAMES or not (e.name or e.value) or b.w * b.h > window.w * window.h / 4:
                continue
            left, right = ((x - window.x) / window.w * _GRID for x in (b.x, b.x + b.w))
            top, bottom = ((y - window.y) / window.h * _GRID for y in (b.y, b.y + b.h))
            seen.update((i, j) for i in range(max(0, int(left)), min(_GRID, int(right) + 1))
                        for j in range(max(0, int(top)), min(_GRID, int(bottom) + 1)))
        return len(seen) >= _GRID * _GRID * _TOLD

    def should_attach(
        self, snapshot: AXSnapshot | None, *, requested: bool = False, after_failure: bool = False,
        first: bool = False, words: str = "",
    ) -> bool:
        if self.always or requested:
            return True
        if first and self.first_look and (_ABOUT_LOOKS.search(words) or not self.is_told(snapshot)):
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
    names: dict[str, str] | None = None,  # words of theirs that sound like a program on this computer
) -> str:
    parts: list[str] = []
    if task:
        parts.append(f"Task: {task}")
    for note in user_notes or []:
        parts.append(f"User: {note}")
    if overheard:
        parts.append("Heard just before, probably not for you: " + " / ".join(overheard))
    if known:
        parts.append("What you remember that may help:\n" + known)
    if asked:
        # a long spoken request arrives in pieces over many turns; without the list, parts of
        # it were simply forgotten (two of four windows in one real session)
        parts.append("All they said during this task, in order (later words win; some is only chatter):\n" + "\n".join(f"{i}. {n[:300]}" for i, n in enumerate(asked[-14:], 1))
                     + ("" if speaking else
                        "\nDo every part that is not done yet."))
    if speaking:
        parts.append(f'The user is STILL SPEAKING. Heard so far, unfinished: "{speaking}"')
    if names:
        parts.append("\n".join(f'"{said}" sounds like the program {name}' for said, name in names.items()))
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
