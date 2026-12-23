"""Intent router: simple commands become actions with no model call.

Regex rules only, well under 5 ms (measured in tests/decide/test_decide_router.py). When a
rule is unsure it returns no actions and the utterance goes to the planner. Being wrong is
worse than being slow here, so every rule is conservative:

    scroll up/down/left/right [n | a lot | a bit | to the top/bottom]   page up / page down
    go back / go forward                open <app|url> / switch to <app>
    type <text>                         press/hit <key combo> ("command shift t", "escape")
    click/press <name>                  only when exactly one element matches the name
    select all, copy, cut, paste, undo, redo, save, new tab, close tab, reopen tab,
    new window, reload, find, zoom in/out   (cmd on macOS, ctrl elsewhere)
    take a screenshot (kept on the Desktop)  open my <name> profile (Chrome, macOS)

Compound commands joined by "then" / "and then" route only if every part routes.
"""

from __future__ import annotations

import re

from ..core import russian
from ..core.interfaces import IntentRouter, RouteResult
from ..core.keys import parse_combo
from ..core.protocol import CHROME_PROFILE, format_action
from ..core.types import (
    SCROLL_SCREEN,
    SCROLL_TO_END,
    VOLUME_STEP,
    Action,
    ActionKind,
    AXSnapshot,
    Target,
    UIElement,
)
from .prompt import mod_key

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "a couple": 2, "a couple of": 2, "a few": 3, "once": 1, "twice": 2,
}
_SCROLL_A_LOT = 25  # tenths of what is seen, as in Action.amount
_SCROLL_A_BIT = 3
_MOST_SCROLLS = 20
_MAX_REPEAT = 20

_PREFIX = re.compile(
    r"^(?:(?:hey\s+)?tezdive[,:]?\s+)?(?:(?:please|pls|ok(?:ay)?|now|just|can you|could you|"
    r"would you|will you)[,]?\s+)*",
    re.IGNORECASE,
)
_SUFFIX = re.compile(r"(?:[,]?\s+(?:please|for me|now|thanks|thank you))+$", re.IGNORECASE)
_TRAIL_PUNCT = re.compile(r"[\s.!?,;]+$")
_RUSSIAN_SPLIT = re.compile(russian.SEPARATOR, re.IGNORECASE)
_SPLIT = re.compile(r"\s*,?\s*(?:\band\s+then\b|\bthen\b|;)\s*", re.IGNORECASE)

# ---- scroll
_SCROLL = re.compile(
    r"^(?:scroll|swipe)(?:\s+(?:the\s+)?(?:page|screen|window|view))?\s+"
    r"(?P<dir>up|down|left|right)"
    r"(?:\s+(?P<amt>.+?))?$",
    re.IGNORECASE,
)
_SCROLL_TO = re.compile(
    r"^(?:scroll|go|jump)\s+(?:all\s+the\s+way\s+)?(?:to\s+)?(?:the\s+)?(?P<end>top|bottom)"
    r"(?:\s+of\s+the\s+(?:page|screen|window))?$",
    re.IGNORECASE,
)
_PAGE = re.compile(r"^(?:press\s+|hit\s+)?page\s+(?P<dir>up|down)$", re.IGNORECASE)

_QUIT = re.compile(r"^(?:quit|exit|close|shut\s+down)\s+(?:the\s+)?(?P<name>.+?)(?:\s+(?:app|program))?$", re.IGNORECASE)

# ---- navigation
_BACK = re.compile(r"^(?:go|navigate|move)\s+back(?:\s+a\s+page|\s+one\s+page)?$|^back$|^previous page$", re.IGNORECASE)
_FORWARD = re.compile(r"^(?:go|navigate|move)\s+forward(?:\s+a\s+page|\s+one\s+page)?$|^forward$|^next page$", re.IGNORECASE)

# ---- a Chrome profile by its name: "open my main profile", "open Chrome with the Work profile"
_PROFILE = re.compile(
    r"^(?:open|launch|start|switch\s+to|use|go\s+to)\s+(?:(?:google\s+)?chrome\s+(?:with|in|as|on)\s+)?"
    r"(?:my\s+|the\s+)?(?:(?:google\s+)?chrome\s+)?(?P<name>[\w'.-]+(?:\s+[\w'.-]+){0,2}?)\s+"
    r"(?:chrome\s+)?profile(?:\s+(?:in|on|of)\s+(?:google\s+)?chrome)?$"
    r"|^(?:open|switch\s+to|use)\s+(?:the\s+)?(?:(?:google\s+)?chrome\s+)?profile\s+(?:called\s+|named\s+)?"
    r"(?P<name2>[\w'.-]+(?:\s+[\w'.-]+){0,2})$",
    re.IGNORECASE,
)
# ---- a picture of the screen, kept in a file
_SCREENSHOT = re.compile(
    r"^(?:take|save|grab|capture|make)\s+(?:a\s+|the\s+)?(?:screenshot|screen\s*shot|screen\s+grab|"
    r"picture\s+of\s+(?:the|my)\s+screen)(?:\s+of\s+(?:the|my|this)\s+screen)?(?:\s+and\s+save\s+it)?"
    r"(?:\s+(?:to|on|in)\s+(?:the\s+|my\s+)?desktop)?$|^screenshot(?:\s+(?:this|it))?$",
    re.IGNORECASE,
)

# ---- apps
_OPEN = re.compile(
    r"^(?P<verb>open|launch|start|switch\s+to|go\s+to|go\s+on(?:\s+to)?|take\s+me\s+to|visit|bring\s+up)\s+"
    r"(?:the\s+)?(?P<name>.+?)(?:\s+(?:app|application|window))?$",
    re.IGNORECASE,
)
# Websites people name as if they were apps. "open YouTube" used to try an app called YouTube,
# fail, and fall back to the planner (3.5 s in a real session instead of 0.3 s).
_SITES = {
    "youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
    "wikipedia": "https://www.wikipedia.org", "github": "https://github.com", "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com", "netflix": "https://www.netflix.com", "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "reddit": "https://www.reddit.com", "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai", "google drive": "https://drive.google.com", "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com", "google calendar": "https://calendar.google.com",
    "google maps": "https://maps.google.com", "hacker news": "https://news.ycombinator.com",
    "stack overflow": "https://stackoverflow.com", "whatsapp web": "https://web.whatsapp.com",
}
_BROWSER_NAMES = {
    "chrome": "Google Chrome", "google chrome": "Google Chrome", "safari": "Safari", "arc": "Arc",
    "firefox": "Firefox", "edge": "Microsoft Edge", "brave": "Brave Browser",
}
_IN_BROWSER = re.compile(
    r"^(?P<what>.+?),?\s+(?:on|in|using|with)\s+(?:the\s+)?(?P<browser>google\s+chrome|chrome|safari|arc|firefox|edge|brave)"
    r"(?:\s+browser)?$", re.IGNORECASE)
_SITE_TAIL = re.compile(r"\s+(?:again|please|now|home\s*page|homepage|website|site|web\s*site|\.com|dot\s+com)$",
                        re.IGNORECASE)
_URL = re.compile(
    r"^(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/\S*)?$", re.IGNORECASE
)
_APP_NAME = re.compile(r"^[\w][\w .&'+-]{0,39}$")
_NOT_APP_WORDS = {
    "a", "an", "my", "this", "that", "it", "new", "tab", "tabs", "file", "files", "folder",
    "document", "page", "link", "mode", "theme", "view", "setting", "settings", "preferences",
    "account", "channel", "chat", "conversation", "message", "email", "mail", "inbox", "top",
    "bottom", "next", "previous", "last", "first", "and", "then", "with", "in", "on", "from",
    "for", "to", "of", "dark", "light", "fullscreen", "full", "screen", "line", "section",
    "menu", "dialog", "sidebar", "panel", "item",
}
# Settings / Mail are real app names; allow them when they are the whole name.
_MULTI_APP_OK = {"system settings", "system preferences", "activity monitor", "app store",
                 "google chrome", "visual studio code", "microsoft word", "microsoft excel",
                 "microsoft outlook", "microsoft teams", "file explorer", "task manager"}
_SOLO_APP_OK = {"settings", "mail", "messages", "notes", "calendar", "reminders", "photos",
                "music", "maps", "terminal", "finder", "safari", "preview", "files"}
_OWN_APPS = {"mail", "messages", "notes", "calendar", "reminders", "photos"}


def names_known_to_rules() -> set[str]:
    """Apps and sites that can be opened on hearing the name, without checking that they exist."""
    return {*_SITES, *_BROWSER_NAMES, *(b.lower() for b in _BROWSER_NAMES.values()), *_SOLO_APP_OK, *_MULTI_APP_OK}


# ---- the computer's sound
_VOLUME = re.compile(r"^(?:set|turn|put)\s+(?:the\s+)?(?:volume|sound)\s+(?:to\s+(?P<to>\d{1,3})%?|"
                     r"(?P<way>up|down)(?:\s+(?:by\s+(?P<by>\d{1,3})%?|(?P<much>a\s+bit|a\s+little|a\s+lot)))?)$", re.IGNORECASE)
_MUTE = re.compile(r"^(?P<verb>mute|unmute)(?:\s+(?:the\s+)?(?:sound|volume|computer|mac|it))?$", re.IGNORECASE)
_PLAYBACK = re.compile(r"^(?:(?P<verb>pause|resume)(?:\s+(?:the\s+)?(?:playback|video|music|song|it))?|"
                       r"(?P<which>next|previous)\s+(?:track|song|video))$", re.IGNORECASE)

# ---- typing
_TYPE = re.compile(r"^(?:type\s+in|type\s+out|write\s+out|type)\s+(?P<text>.+)$", re.IGNORECASE | re.DOTALL)
_TYPE_QUOTED = re.compile(r'^(?:type\s+in|type\s+out|write\s+out|type|write|enter)\s+["“](?P<text>.+)["”]$',
                          re.IGNORECASE | re.DOTALL)
_COMPOSE = re.compile(
    r"^(?:a|an|the|my|some|something|anything)\s+(?:\w+\s+){0,2}?(?:reply|response|message|email|"
    r"e-mail|note|summary|comment|review|letter|tweet|post|paragraph|description|answer|"
    r"password|address|name|search|query|caption|title|thank|poem|haiku|story|essay|list|joke|"
    r"sentence|line|bio|speech|song|article|report|greeting|outline|draft|plan)"
    # "type a few words about the sea": asking for writing, not dictating those exact words
    r"|^(?:a|an|the|my|some|something|anything|\d+|two|three|four|five|six|ten|few)\b.{0,60}?\babout\b",
    re.IGNORECASE,
)
_TYPE_HAS_TARGET = re.compile(r"\s(?:into|in|on)\s+(?:the|a|this|that|my)\s", re.IGNORECASE)

# ---- keys
_PRESS = re.compile(
    r"^(?:press|hit|tap|push|key)\s+(?:the\s+)?(?P<keys>.+?)"
    r"(?:\s+(?:key|keys|button))?(?:\s+(?P<times>twice|once|\w+\s+times|\d+\s*x?))?$",
    re.IGNORECASE,
)
_WORD_MODS = {
    "command": "cmd", "cmd": "cmd", "commands": "cmd", "control": "ctrl", "ctrl": "ctrl",
    "option": "alt", "alt": "alt", "shift": "shift", "function": "fn", "fn": "fn",
    "super": "cmd", "windows": "cmd", "win": "cmd", "meta": "cmd",
}
# "left", "right right", "up then left", "go down twice": moves in a game, slides, a list
_MOVE_WORDS = {"left": "left", "right": "right", "up": "up", "down": "down", "top": "up", "bottom": "down",
               "upward": "up", "upwards": "up", "downward": "down", "downwards": "down",
               "leftward": "left", "rightward": "right"}
_MOVE_FILLER = {"go", "move", "press", "and", "then", "please", "arrow", "to", "the",
                "again", "okay", "ok", "key", "side"}


def moves_in(text: str) -> list[str]:
    """The arrow keys meant by an utterance made of directions and nothing else, or []."""
    words = re.sub(r"[^\w\s]", " ", text.lower()).split()
    out: list[str] = []
    for w in words:
        if w in _MOVE_WORDS:
            out.append(_MOVE_WORDS[w])
        elif w in ("twice", "thrice") and out:
            out += [out[-1]] * (1 if w == "twice" else 2)
        elif w not in _MOVE_FILLER:
            return []
    return out if len(out) <= 12 else []


_WORD_KEYS = {
    "enter": "enter", "return": "enter", "escape": "escape", "esc": "escape", "tab": "tab",
    "space": "space", "spacebar": "space", "space bar": "space", "backspace": "backspace",
    "back space": "backspace", "delete": "delete", "del": "delete", "forward delete": "delete",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "up arrow": "up", "down arrow": "down", "left arrow": "left", "right arrow": "right",
    "arrow up": "up", "arrow down": "down", "arrow left": "left", "arrow right": "right",
    "home": "home", "end": "end", "page up": "pageup", "page down": "pagedown",
    "pageup": "pageup", "pagedown": "pagedown", "plus": "+", "minus": "-", "comma": ",",
    "period": ".", "dot": ".", "slash": "/", "backslash": "\\", "semicolon": ";",
    "equals": "=", "left bracket": "[", "right bracket": "]", "question mark": "?",
}
_BARE_KEY = re.compile(
    r"^(?:enter|return|escape|esc|tab|space|backspace|shift\s+tab|"
    r"(?:up|down|left|right)\s+arrow|arrow\s+(?:up|down|left|right))$",
    re.IGNORECASE,
)

# ---- click by name
_CLICK = re.compile(
    r"^(?P<verb>click\s+on|click|tap\s+on|tap|press|hit|push|select|choose|check|uncheck|toggle|"
    r"double[\s-]?click(?:\s+on)?|right[\s-]?click(?:\s+on)?)\s+"
    r"(?:the\s+|on\s+the\s+)?(?P<name>.+?)$",
    re.IGNORECASE,
)
_ROLE_WORDS = {
    "button": {"button"}, "link": {"link"}, "tab": {"tab"}, "checkbox": {"checkbox"},
    "check box": {"checkbox"}, "menu item": {"menuitem"}, "item": {"menuitem", "row"},
    "field": {"textfield"}, "text field": {"textfield"}, "box": {"textfield", "checkbox"},
    "option": {"menuitem", "row"}, "row": {"row"}, "icon": {"button", "link"},
}
_ROLE_SUFFIX = re.compile(
    r"^(?P<name>.+?)\s+(?P<role>button|link|tab|checkbox|check box|menu item|item|text field|"
    r"field|box|option|row|icon)$",
    re.IGNORECASE,
)
_UNCLICKABLE = {"window"}

# ---- shortcuts: phrase -> (combo on mac, combo elsewhere); "{mod}" is cmd/ctrl
_SHORTCUTS: list[tuple[re.Pattern[str], str, str, str]] = []


def _sc(pattern: str, name: str, mac: str, other: str | None = None) -> None:
    _SHORTCUTS.append((re.compile(f"^(?:{pattern})$", re.IGNORECASE), name, mac, other or mac))


_IT = r"(?:\s+(?:it|that|this|them|those|the\s+(?:text|selection|selected\s+text)))?"
_sc(r"select\s+(?:all|everything)(?:\s+(?:the\s+)?text)?|highlight\s+(?:all|everything)", "select_all", "{mod}+a")
_sc(r"copy" + _IT + r"(?:\s+to\s+(?:the\s+)?clipboard)?", "copy", "{mod}+c")
_sc(r"cut" + _IT, "cut", "{mod}+x")
_sc(r"paste" + _IT + r"(?:\s+(?:here|it\s+here))?", "paste", "{mod}+v")
_sc(r"undo" + _IT + r"|undo\s+(?:the\s+)?last\s+(?:change|action|thing)", "undo", "{mod}+z")
_sc(r"redo" + _IT, "redo", "cmd+shift+z", "ctrl+y")
_sc(r"save(?:\s+(?:it|this|that|the\s+(?:file|document|doc|changes)|(?:my\s+)?changes))?", "save", "{mod}+s")
_sc(r"(?:open\s+(?:a\s+)?)?new\s+tab|open\s+(?:a\s+)?tab", "new_tab", "{mod}+t")
_sc(r"close\s+(?:the\s+|this\s+)?(?:current\s+)?tab", "close_tab", "{mod}+w")
_sc(r"(?:re-?open|restore)\s+(?:the\s+)?(?:last\s+)?closed\s+tab|undo\s+close\s+tab", "reopen_tab",
    "{mod}+shift+t")
_sc(r"(?:open\s+(?:a\s+)?)?new\s+window", "new_window", "{mod}+n")
_sc(r"(?:reload|refresh)(?:\s+(?:the|this)\s+page|\s+it)?", "reload", "{mod}+r")
_sc(r"zoom\s+in", "zoom_in", "{mod}+=")
_sc(r"zoom\s+out", "zoom_out", "{mod}+-")
_sc(r"(?:open\s+)?find(?:\s+on\s+(?:this\s+)?page)?|search\s+(?:this|the)\s+page", "find", "{mod}+f")
# Spoken commands that are one key press in nearly every app. Each one handled here acts about
# 0.3 s after the words end; through the planner the same request takes 1 to 2 s.
_TOO = r"(?:\s+(?:too|to|as\s+well|also))?"  # "to": how speech recognisers often write "too"
for _word, _key in (("bold", "b"), ("italics?|italicised|italicized", "i"), ("underlined?|underline", "u")):
    _sc(rf"(?:make|turn|set){_IT}\s+(?:to\s+)?(?:{_word}){_TOO}|(?:{_word}){_IT}{_TOO}",
        _word.split("|")[0].rstrip("?s"), "{mod}+" + _key)
_sc(r"(?:make|create|open|start)\s+(?:a\s+|another\s+)?new\s+(?:document|doc|file|note)|new\s+(?:document|doc|file)",
    "new_document", "{mod}+n")
_sc(r"close\s+(?:the\s+|this\s+)?(?:current\s+)?window", "close_window", "{mod}+w")
_sc(r"minimi[sz]e(?:\s+(?:the|this)\s+window|\s+it)?", "minimize", "cmd+m", "super+down")
_sc(r"(?:go\s+to\s+(?:the\s+)?)?next\s+tab", "next_tab", "ctrl+tab")
_sc(r"(?:go\s+to\s+(?:the\s+)?)?(?:previous|prior)\s+tab", "previous_tab", "ctrl+shift+tab")


def _norm_space(s: str) -> str:
    return " ".join(s.split())


def parse_amount(text: str | None) -> int | None:
    """'5', '5 times', 'by 5', 'three' (screenfuls), 'a lot', 'a bit' -> tenths of the visible
    height; None if unrecognised."""
    if not text:
        return SCROLL_SCREEN
    t = text.lower().strip()
    t = re.sub(r"^(?:by|about|like)\s+", "", t)
    t = re.sub(r"\s+(?:times|screens|pages|more)$", "", t).strip()
    if t in {"", "more", "some", "again"}:
        return SCROLL_SCREEN
    if t.isdigit():
        return max(1, min(int(t), _MOST_SCROLLS)) * SCROLL_SCREEN
    if t in _NUMBER_WORDS:
        return _NUMBER_WORDS[t] * SCROLL_SCREEN
    if re.fullmatch(r"(?:a\s+)?(?:lot|bunch|ton|lots|way\s+(?:up|down)|a\s+lot|far|much|loads)", t):
        return _SCROLL_A_LOT
    if re.fullmatch(r"(?:a\s+)?(?:little(?:\s+bit)?|bit|tad|touch|smidge)|slightly|a\s+little\s+bit", t):
        return _SCROLL_A_BIT
    return None


def parse_times(text: str | None) -> int | None:
    if not text:
        return 1
    t = text.lower().strip()
    if t in {"once"}:
        return 1
    if t in {"twice"}:
        return 2
    m = re.fullmatch(r"(\w+)\s*(?:times|x)?", t)
    if not m:
        return None
    w = m.group(1)
    n = int(w) if w.isdigit() else _NUMBER_WORDS.get(w)
    if n is None or n < 1:
        return None
    return min(n, _MAX_REPEAT)


def natural_combo(text: str) -> str | None:
    """'command shift t' / 'cmd+shift+t' / 'control-c' / 'the enter key' -> 'cmd+shift+t'.
    Returns None unless the result parses with core.keys.parse_combo."""
    t = text.lower().strip()
    t = re.sub(r"^(?:the|a)\s+", "", t)
    t = re.sub(r"\s+(?:key|keys|button)$", "", t)
    t = t.replace(" and ", " ").replace(" plus ", " ")
    if t in _WORD_KEYS:
        return parse_combo_str(_WORD_KEYS[t])
    if "+" in t and " " not in t.strip("+"):
        return parse_combo_str(t)
    words = re.split(r"[\s-]+", t) if not t.endswith("-") else t.split()
    mods: list[str] = []
    i = 0
    while i < len(words) and words[i] in _WORD_MODS:
        mods.append(_WORD_MODS[words[i]])
        i += 1
    rest = " ".join(words[i:])
    if not rest:
        return None
    key = _WORD_KEYS.get(rest, rest)
    if len(key) != 1 and key not in _WORD_KEYS.values():
        return None
    if not mods and len(key) == 1 and key.isalpha() and text.strip().lower() not in {key}:
        return None
    return parse_combo_str("+".join([*mods, key]))


def parse_combo_str(s: str) -> str | None:
    try:
        c = parse_combo(s)
    except ValueError:
        return None
    return "+".join([*c.modifiers, c.key])


class RuleRouter(IntentRouter):
    """Regex intent router. `platform_name` picks cmd (macOS) or ctrl (elsewhere) for
    shortcuts; `known_apps` (optional, case-insensitive) makes open/switch stricter."""

    def __init__(self, platform_name: str = "macos", known_apps: set[str] | None = None) -> None:
        self.platform_name = platform_name
        self.apps = russian.AppNames()  # programs on this Mac, found by how their name sounds
        self.mod = mod_key(platform_name)
        self.is_mac = self.mod == "cmd"
        self.known_apps = {a.lower(): a for a in known_apps} if known_apps else None

    # ------------------------------------------------------------ public

    def route(self, utterance: str, snapshot: AXSnapshot | None) -> RouteResult:
        res = self._route(utterance, snapshot)
        for a in res.actions:
            a.raw = format_action(a)  # what a planner would have written, for logs/transcripts
        return res

    def _route_russian(self, utterance: str, snapshot: AXSnapshot | None) -> RouteResult:
        """Each Russian command as the English one it means; all of them must be known."""
        nothing = RouteResult([], 0.0, "")
        if (english := russian.to_english(utterance, self.apps)) is not None:
            return self._route_one(english, snapshot)
        parts = [p for p in _RUSSIAN_SPLIT.split(utterance) if p.strip()]
        actions: list[Action] = []
        rules: list[str] = []
        for part in parts if len(parts) > 1 else []:
            english = russian.to_english(part, self.apps)
            r = self._route_one(english, snapshot) if english is not None else nothing
            if not r.actions:
                return nothing
            actions.extend(r.actions)
            rules.append(r.rule)
        return RouteResult(actions, 0.9, "+".join(rules)) if actions else nothing

    def _route(self, utterance: str, snapshot: AXSnapshot | None) -> RouteResult:
        if russian.is_russian(utterance) and not _TYPE.match(self._clean(utterance)):
            return self._route_russian(utterance, snapshot)
        text = self._clean(utterance)
        if not text:
            return RouteResult([], 0.0, "")
        if moves := moves_in(utterance):
            return RouteResult([Action(ActionKind.KEY, text=m, raw=f"key {m}") for m in moves], 1.0, "moves")
        # Compound first ("type hello then press enter" is two commands), whole utterance
        # second ("type now and then" is one).
        parts = _SPLIT.split(text)
        if len(parts) > 1 and all(p.strip() for p in parts):
            actions: list[Action] = []
            rules: list[str] = []
            for p in parts:
                r = self._route_one(self._clean(p), snapshot)
                if not r.actions:
                    break
                actions.extend(r.actions)
                rules.append(r.rule)
            else:
                return RouteResult(actions, 0.9, "+".join(rules))
        return self._route_one(text, snapshot)

    # ------------------------------------------------------------ rules

    @staticmethod
    def _clean(utterance: str) -> str:
        t = _norm_space(utterance)
        t = _PREFIX.sub("", t)
        t = _TRAIL_PUNCT.sub("", t)
        t = _SUFFIX.sub("", t)
        return t.strip()

    def _key(self, combo: str, rule: str, times: int = 1, conf: float = 1.0) -> RouteResult:
        combo = combo.replace("{mod}", self.mod)
        acts = [Action(ActionKind.KEY, text=combo, raw=f"key {combo}") for _ in range(times)]
        return RouteResult(acts, conf, rule)

    def _route_one(self, text: str, snap: AXSnapshot | None) -> RouteResult:
        if not text:
            return RouteResult([], 0.0, "")
        for fn in (self._scroll, self._sound, self._shortcut, self._nav, self._type, self._press_key,
                   self._extras, self._quit, self._open, self._click):
            r = fn(text, snap)
            if r is not None:
                return r
        return RouteResult([], 0.0, "")

    def _scroll(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        if m := _PAGE.match(text):
            return self._key("page" + m.group("dir").lower(), "page")
        if m := _SCROLL_TO.match(text):
            # (not a key: Cmd+Down is something else in many programs, and moves the cursor in a text)
            end = m.group("end").lower()
            d = "up" if end == "top" else "down"
            return RouteResult([Action(ActionKind.SCROLL, direction=d, amount=SCROLL_TO_END,
                                       raw=f"scroll {d} {SCROLL_TO_END}")], 1.0, "scroll_to_" + end)
        m = _SCROLL.match(text)
        if not m:
            return None
        amt = parse_amount(m.group("amt"))
        if amt is None:
            return RouteResult([], 0.0, "")  # "scroll down to the comments" -> planner
        d = m.group("dir").lower()
        return RouteResult(
            [Action(ActionKind.SCROLL, direction=d, amount=amt, raw=f"scroll {d} {amt}")], 1.0, "scroll"
        )

    def _sound(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        if m := _VOLUME.match(text):
            way = (m.group("way") or "").lower()
            much = {"bit": VOLUME_STEP // 2, "little": VOLUME_STEP // 2, "lot": VOLUME_STEP * 2}.get(
                (m.group("much") or "").lower().split(" ")[-1], VOLUME_STEP)
            action = Action(ActionKind.VOLUME, direction=way, amount=min(100, int(m.group("to") or m.group("by") or much)))
        elif m := _MUTE.match(text):
            action = Action(ActionKind.VOLUME, direction=m.group("verb").lower())
        elif m := _PLAYBACK.match(text):
            verb = (m.group("verb") or m.group("which")).lower()
            action = Action(ActionKind.PLAYBACK, text={"resume": "play"}.get(verb, verb))
        else:
            return None
        return RouteResult([action], 1.0, "sound")

    def _shortcut(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        for pat, name, mac, other in _SHORTCUTS:
            if pat.match(text):
                return self._key(mac if self.is_mac else other, name)
        return None

    def _nav(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        if _BACK.match(text):
            return self._key("cmd+[" if self.is_mac else "alt+left", "back")
        if _FORWARD.match(text):
            return self._key("cmd+]" if self.is_mac else "alt+right", "forward")
        return None

    def _type(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        m = _TYPE_QUOTED.match(text)
        if m:
            body = m.group("text")
        else:
            m = _TYPE.match(text)
            if not m:
                return None
            body = m.group("text").strip()
            if _COMPOSE.match(body) or _TYPE_HAS_TARGET.search(" " + body):
                return RouteResult([], 0.0, "")  # compose / targeted typing -> planner
        if not body:
            return RouteResult([], 0.0, "")
        return RouteResult([Action(ActionKind.TYPE, text=body, raw=f"type {body!r}")], 0.95, "type")

    def _press_key(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        if _BARE_KEY.match(text) or re.fullmatch(
            r"(?:(?:command|cmd|control|ctrl|option|alt|shift|fn)[\s+-]+)+\S+", text, re.IGNORECASE
        ):
            combo = natural_combo(text)
            if combo:
                return self._key(combo, "key")
        m = _PRESS.match(text)
        if not m:
            return None
        combo = natural_combo(m.group("keys"))
        if combo is None:
            return None  # maybe "press Save": let the click rule try
        times = parse_times(m.group("times"))
        if times is None:
            return None
        return self._key(combo, "key", times)

    def _extras(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        """A screenshot kept on the Desktop; Chrome as one of the user's profiles."""
        if _SCREENSHOT.match(text):
            return RouteResult([Action(ActionKind.SCREENSHOT, text="desktop")], 1.0, "screenshot")
        if (m := _PROFILE.match(text)) and self.is_mac:
            name = (m.group("name") or m.group("name2")).strip()
            if name.lower() not in {"a", "new", "this", "that", "your", "his", "her", "their", "linkedin", "github",
                                    "facebook", "instagram", "twitter", "user"}:
                return RouteResult([Action(ActionKind.OPEN, text=CHROME_PROFILE + name)], 0.95, "chrome_profile")
        return None

    def _quit(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        """Only a program that has a window now: "close the photo" is for the planner."""
        m = _QUIT.match(text)
        if not m:
            return None
        there = [w.app.strip("\u200e ") for w in snap.windows] if snap is not None else []
        said = m.group("name").strip()
        meant = {said.casefold(), (russian.AppNames(there).find(said) or "").casefold()}
        name = next((a for a in there if a.casefold() in meant), None)
        return RouteResult([Action(ActionKind.QUIT, text=name, raw=f'quit "{name}"')], 1.0, "quit") if name else None

    def _open(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        m = _OPEN.match(text)
        if not m:
            return None
        verb = _norm_space(m.group("verb").lower())
        name = m.group("name").strip().strip('"“”')
        # "open Gmail on Chrome": bring that browser forward, then the page opens in it
        b = _IN_BROWSER.match(name)
        if b and verb != "switch to":
            inner = self._open(f"open {b.group('what')}", snap)
            browser = _BROWSER_NAMES[_norm_space(b.group("browser").lower())]
            if inner is not None and inner.actions and inner.rule in ("open_site", "open_url"):
                first = Action(ActionKind.OPEN, text=browser, raw=f'open "{browser}"')
                return RouteResult([first, *inner.actions], 0.95, "open_in_browser")
        if _URL.match(name) and verb not in {"switch to"}:
            return RouteResult([Action(ActionKind.OPEN, text=name, raw=f'open "{name}"')], 0.95, "open_url")
        site = name.lower()
        while (cut := _SITE_TAIL.sub("", site)) != site:
            site = cut
        site = re.sub(r"^my\s+", "", site).strip()
        if site in _SITES and verb != "switch to":
            url = _SITES[site]
            return RouteResult([Action(ActionKind.OPEN, text=url, raw=f'open "{url}"')], 0.95, "open_site")
        if name.lower() in _BROWSER_NAMES and verb == "start":
            verb = "open"  # (but "start music" may mean play some)
        if re.sub(r"^my\s+", "", name.lower()) in _OWN_APPS:
            name = re.sub(r"^my\s+", "", name, flags=re.IGNORECASE)  # "open my notes"
        if verb not in {"open", "launch", "switch to", "bring up"}:
            return RouteResult([], 0.0, "")  # "go to the settings page" -> planner
        if self.known_apps is not None:
            app = self.known_apps.get(name.lower())
            if app is None:
                return RouteResult([], 0.0, "")
            return RouteResult([Action(ActionKind.OPEN, text=app, raw=f'open "{app}"')], 1.0, "open")
        words = name.lower().split()
        if not _APP_NAME.match(name) or len(words) > 3:
            return RouteResult([], 0.0, "")
        if (len(words) == 1 and words[0] in _SOLO_APP_OK) or " ".join(words) in _MULTI_APP_OK:
            pass
        elif any(w in _NOT_APP_WORDS for w in words):
            return RouteResult([], 0.0, "")
        app = name if any(c.isupper() for c in name) else name.title()
        return RouteResult([Action(ActionKind.OPEN, text=app, raw=f'open "{app}"')], 0.9, "open")

    def _click(self, text: str, snap: AXSnapshot | None) -> RouteResult | None:
        m = _CLICK.match(text)
        if not m or snap is None:
            return None
        verb = re.sub(r"[\s-]+", "_", m.group("verb").lower())
        kind = ActionKind.CLICK
        if verb.startswith("double"):
            kind = ActionKind.DOUBLE_CLICK
        elif verb.startswith("right"):
            kind = ActionKind.RIGHT_CLICK
        name = m.group("name").strip().strip('"“”')
        el = self.match_element(name, snap)
        if el is None:
            return RouteResult([], 0.0, "")
        if verb in {"check", "uncheck"} and el.role != "checkbox":
            return RouteResult([], 0.0, "")
        verb_text = kind.value
        return RouteResult(
            [Action(kind, target=Target(element=el.id), raw=f"{verb_text} #{el.id}")], 0.9, "click_name"
        )

    # ------------------------------------------------------------ matching

    @staticmethod
    def match_element(name: str, snap: AXSnapshot) -> UIElement | None:
        """Exactly one enabled, clickable element named `name` (case-insensitive), else a
        unique prefix match. A trailing role word ("Save button") narrows by role."""
        roles: set[str] | None = None
        q = name.lower().strip()
        candidates = [e for e in snap.elements.values() if e.name and e.role not in _UNCLICKABLE]

        def pick(query: str, role_filter: set[str] | None) -> UIElement | None:
            pool = [e for e in candidates if role_filter is None or e.role in role_filter]
            exact = [e for e in pool if _norm_space(e.name).lower() == query]
            if len(exact) == 1:
                return exact[0] if exact[0].enabled else None
            if len(exact) > 1:
                return None
            prefix = [e for e in pool if _norm_space(e.name).lower().startswith(query)]
            if len(prefix) == 1 and len(query) >= 3:
                return prefix[0] if prefix[0].enabled else None
            return None

        hit = pick(q, None)
        if hit is not None:
            return hit
        if rm := _ROLE_SUFFIX.match(q):
            roles = _ROLE_WORDS.get(rm.group("role").lower())
            return pick(rm.group("name").strip(), roles)
        return None
