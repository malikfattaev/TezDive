"""The overlay helper for macOS, in Coral (docs/design/overlay-v3.md section 0; behaviour from
overlay-v2.md). Run as its own process (`python -m tezdive.overlay.mac_app`); it reads one JSON
message per line on stdin (see bridge.py) and prints {"t": "hotkey"} on stdout when Right Option
is tapped twice, and clicks on its buttons.

What it draws, and where:
- the capsule, inside the menu-bar height beside the camera (`place.menu_bar`); below the camera
  only when nothing but desktop is there, or as the drop when the menu bar has no room;
- cards (answers, questions, a yes, trouble, the countdown's label) at a free home, off tab bars,
  faces, tags, canvas widgets, the pointer and TezDive's target; the home is kept for 30 s. A card
  without buttons goes see-through under the mouse and lets clicks through; Esc closes it;
- the history, after the pointer rests 0.35 s on the capsule;
- TezDive's pointer (two pointers riding together), the outline, the teaching tag and the
  countdown ring on the real button, in a window over everything;
- drawings, name tags and the canvas, in a window of their own that recordings do capture (the
  rest is left out of captures unless TEZDIVE_OVERLAY_CAPTURABLE is set).

A separate process because AppKit needs the main thread's run loop, which the agent's asyncio
loop occupies. Never imported by tests: everything here talks to the window server. To look at
it: `python -m tezdive.overlay.mac_look DIR` draws every state off screen into pictures.

Coordinates in messages are screen points with the origin at the top left of the main display
(the same as the accessibility tree); layers use a bottom-left origin, so y is flipped here.
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from collections import deque
from typing import Any

import AppKit
import objc
import Quartz
from PyObjCTools import AppHelper

from . import coral
from .coral import Capsule, Card
from .mac_draw import (
    DEAD_S,
    MARKER,
    MARKER_FIELD,
    Sheet,
    _Button,
    button,
    button_size,
    col,
    cut,
    glass,
    moving,
    orb,
    panel,
    pointer_layer,
    stop_glyph,
    text_layer,
    width_of,
    wrap,
)
from .mac_room import MenuRoom, Room
from .place import Bar, blockers, choose_home, homes, label_place, menu_bar, newest_lines, ring

RIGHT_OPTION_KEYCODE = 61
ESC_KEYCODE = 53
DOUBLE_TAP_S = 0.45

# drawings the user asked for (circle, arrow, name tag...): colour name -> (r, g, b)
PALETTE = {
    "coral": (0.910, 0.376, 0.235), "red": (1.00, 0.23, 0.19), "orange": (1.00, 0.58, 0.00),
    "yellow": (1.00, 0.78, 0.00), "green": (0.20, 0.78, 0.35), "blue": (0.04, 0.52, 1.00),
    "purple": (0.69, 0.32, 0.87), "pink": (1.00, 0.18, 0.57), "white": (1.00, 1.00, 1.00),
    "black": (0.10, 0.10, 0.12),
}
DEFAULT_DRAW_COLOUR = "coral"

# The page every canvas widget lives in. Transparent, the size of the screen, origin top left
# (the same points as the accessibility tree). It can only draw: the policy below and a content
# rule list (see Canvas) refuse every network load, and it cannot be clicked. It reports where
# its widgets are, so cards keep off them.
CANVAS_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; \
script-src 'unsafe-inline' 'unsafe-eval'; img-src data:; media-src data:; font-src data:">
<style>
html,body{margin:0;width:100%;height:100%;background:transparent;overflow:hidden;color:#1D1D1F;
  font-family:-apple-system,system-ui,sans-serif;-webkit-user-select:none;cursor:default}
.tezdive-widget{position:absolute;left:0;top:0}
</style></head><body><script>
(function(){
  const post = m => window.webkit.messageHandlers.tezdive.postMessage(JSON.stringify(m));
  const T = window.TezDive = {widgets:{}, timers:{}, state:{}};
  const short = v => { try { return JSON.stringify(v === undefined ? null : v).slice(0, 2000); }
                       catch (e) { return String(v).slice(0, 2000); } };
  // Wake TezDive: it looks at the screen now and gets `data` and what was stored in the page
  // (TezDive.state, the widget's data-* attributes) in its next turn. At most one a second.
  T.signal = function(name, data, widget){
    const el = widget && T.widgets[widget];
    const state = Object.assign({}, el ? el.dataset : {}, T.state); delete state.name;
    post({t:'signal', name: String(name || 'signal').slice(0, 60), data: short(data), state: short(state),
          widget: el ? widget : ''});
    return true;
  };
  T.clear = function(name){
    for (const n of (name ? [name] : Object.keys(T.widgets))) {
      for (const stop of (T.timers[n]||[])) { try { stop(); } catch(e){} }
      delete T.timers[n];
      if (T.widgets[n]) { T.widgets[n].remove(); delete T.widgets[n]; }
    }
    if (!name) T.state = {};
    T.boxes();
  };
  T.place = function(name, r){
    const el = T.widgets[name]; if (!el || !r) return;
    el.style.left = r[0]+'px'; el.style.top = r[1]+'px';
    el.style.setProperty('--w', r[2]+'px'); el.style.setProperty('--h', r[3]+'px');
    el.dispatchEvent(new CustomEvent('move', {detail:{x:r[0], y:r[1], w:r[2], h:r[3]}}));
  };
  T.set = function(name, html, rect){
    T.clear(name);
    const el = document.createElement('div'); el.className = 'tezdive-widget'; el.dataset.name = name;
    document.body.appendChild(el); T.widgets[name] = el;
    const stops = T.timers[name] = [];
    // timers belong to their widget, so replacing or clearing it stops them
    const every = (f, ms) => { const h = setInterval(f, ms); stops.push(() => clearInterval(h)); return h; };
    const later = (f, ms) => { const h = setTimeout(f, ms); stops.push(() => clearTimeout(h)); return h; };
    const frame = f => { let on = true; stops.push(() => { on = false; });
                         return requestAnimationFrame(t => { if (on) f(t); }); };
    if (rect) T.place(name, rect);
    const tpl = document.createElement('template'); tpl.innerHTML = html;
    const scripts = [...tpl.content.querySelectorAll('script')]; scripts.forEach(s => s.remove());
    el.appendChild(tpl.content);
    try {
      for (const s of scripts)
        (new Function('widget', 'setInterval', 'setTimeout', 'requestAnimationFrame', 'signal', s.textContent))
          .call(el, el, every, later, frame, (n, d) => T.signal(n, d, name));
      post({t:'ok', name});
    } catch (e) { post({t:'error', name, message: String(e && e.message || e)}); }
    T.boxes();
  };
  T.run = function(code){
    T.game.said = '';
    try { (new Function('signal', code))((n, d) => T.signal(n, d));
          post({t:'ok', name:'update', message: T.game.said || ''}); }
    catch (e) { post({t:'error', name:'update', message: String(e && e.message || e)}); }
  };
  // Stop every timer and countdown, and keep what is shown ("stop" said during a game).
  T.halt = function(){
    for (const n of Object.keys(T.timers)) { for (const stop of T.timers[n]) { try { stop(); } catch(e){} } T.timers[n] = []; }
    T.game.counting = false;
  };
  // ---- games: the page keeps the score and applies the rules, so no number is ever typed by hand
  T.game = {players: ['You', 'TezDive'], score: {}, ties: 0, round: 0, last: '', said: '', counting: false};
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  T.drawBoard = function(){
    const g = T.game; let el = T.widgets.board;
    if (!el) { el = document.createElement('div'); el.className = 'tezdive-widget'; el.dataset.name = 'board';
               document.body.appendChild(el); T.widgets.board = el; T.timers.board = []; }
    const rows = g.players.map(p => `<div class="r"><span>${esc(p)}</span><b>${g.score[p] || 0}</b></div>`).join('')
      + (g.useTies ? `<div class="r t"><span>Ties</span><b>${g.ties}</b></div>` : '');
    el.innerHTML = `<style>
      .tb{position:fixed;top:56px;right:24px;min-width:240px;padding:16px 20px 14px;border-radius:18px;
        background:rgba(30,30,32,.9);color:#fff;font:15px -apple-system,system-ui;box-shadow:0 12px 32px rgba(0,0,0,.28);
        -webkit-backdrop-filter:blur(24px)}
      .tb h3{margin:0 0 8px;font-size:12px;font-weight:600;letter-spacing:.02em;color:rgba(255,255,255,.6);text-transform:uppercase}
      .tb .r{display:flex;justify-content:space-between;align-items:baseline;padding:3px 0}
      .tb .r b{font-size:30px;font-weight:700;font-variant-numeric:tabular-nums}
      .tb .t b{font-size:20px;color:rgba(255,255,255,.7)}
      .tb .last{margin-top:8px;font-size:14px;font-weight:600;color:#FF8A6A;min-height:18px}
      .tb .cd{position:fixed;top:40%;left:50%;transform:translate(-50%,-50%);font:800 120px -apple-system;color:#fff;
        text-shadow:0 6px 30px rgba(0,0,0,.45)}
    </style><div class="tb"><h3>${esc(g.title || 'Score')}${g.round ? ' · round ' + g.round : ''}</h3>${rows}
      <div class="last">${esc(g.last)}</div></div>${g.cd ? `<div class="cd">${esc(g.cd)}</div>` : ''}`;
    T.boxes();
  };
  // TezDive.board({players: ['Sam', 'TezDive'], title: 'Rock paper scissors', ties: true}): a new score.
  T.board = function(o){
    o = o || {}; const g = T.game;
    g.players = (o.players && o.players.length ? o.players : g.players).map(String);
    g.title = o.title || g.title || 'Score'; g.useTies = o.ties !== false;
    g.score = {}; g.players.forEach(p => g.score[p] = 0); g.ties = 0; g.round = 0; g.last = ''; g.cd = '';
    T.drawBoard(); g.said = 'New game: ' + g.players.join(' 0, ') + ' 0.'; return g.said;
  };
  const total = () => T.game.players.map(p => `${p} ${T.game.score[p] || 0}`).join(', ')
    + (T.game.useTies ? `, ${T.game.ties} tie${T.game.ties === 1 ? '' : 's'}` : '');
  // TezDive.point('Sam'): a round won.  TezDive.tie(): a round drawn.
  T.point = function(who){
    const g = T.game; who = String(who);
    const name = g.players.find(p => p.toLowerCase() === who.toLowerCase()) || who;
    if (!(name in g.score)) { g.players.push(name); g.score[name] = 0; }
    g.score[name] += 1; g.round += 1; g.last = `${name} wins round ${g.round}`;
    T.drawBoard(); g.said = `${g.last}. ${total()}.`; return g.said;
  };
  T.tie = function(){
    const g = T.game; g.ties += 1; g.round += 1; g.last = `Round ${g.round} is a tie`;
    T.drawBoard(); g.said = `${g.last}. ${total()}.`; return g.said;
  };
  // TezDive.rps('paper'): the user's hand against TezDive.state.myMove (set before the count ends).
  T.rps = function(hand){
    const norm = h => { h = String(h || '').toLowerCase();
      return h.startsWith('r') ? 'rock' : h.startsWith('p') ? 'paper' : h.startsWith('s') ? 'scissors' : ''; };
    const you = norm(hand), me = norm(T.state.myMove), g = T.game;
    if (!g.title) T.board({players: g.players, title: 'Rock paper scissors'});
    if (!you || !me) { g.said = !me ? 'No move of mine was stored before the count ended: play the round again.'
                                    : 'I could not tell the hand: play the round again.'; return g.said; }
    const beats = {rock: 'scissors', paper: 'rock', scissors: 'paper'};
    const human = g.players[0], bot = g.players[1] || 'TezDive';
    let line;
    if (you === me) { T.tie(); line = `Both ${you}: a tie`; }
    else if (beats[you] === me) { T.point(human); line = `${you} beats ${me}: ${human} wins`; }
    else { T.point(bot); line = `${me} beats ${you}: ${bot} wins`; }
    T.state.lastHand = you; g.last = line; T.drawBoard();
    g.said = `${line} round ${g.round}. ${total()}.`; return g.said;
  };
  // TezDive.countdown(3, 'shoot'): big numbers on the screen, then a signal "shoot" wakes TezDive.
  T.countdown = function(n, name){
    const g = T.game; n = Math.max(1, Math.min(10, +n || 3)); name = name || 'countdown ended';
    (T.timers.board = T.timers.board || []).forEach(s => { try { s(); } catch(e){} }); T.timers.board = [];
    g.counting = true; let left = n; g.cd = String(left); T.drawBoard();
    const h = setInterval(() => {
      left -= 1; g.cd = left > 0 ? String(left) : 'Go!'; T.drawBoard();
      if (left <= 0) { clearInterval(h); g.counting = false;
        const k = setTimeout(() => { g.cd = ''; T.drawBoard(); }, 900); T.timers.board.push(() => clearTimeout(k));
        T.signal(name, {round: g.round + 1}); }
    }, 1000);
    T.timers.board.push(() => clearInterval(h));
    g.said = `Counting down from ${n}.`; return g.said;
  };
  // where each widget is drawn: the union of what it holds, in screen points
  T.boxes = function(){
    const out = {};
    for (const [n, el] of Object.entries(T.widgets)) {
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const k of [el, ...el.querySelectorAll('*')].slice(0, 300)) {
        const r = k.getBoundingClientRect();
        if (r.width < 1 || r.height < 1) continue;
        x0 = Math.min(x0, r.left); y0 = Math.min(y0, r.top); x1 = Math.max(x1, r.right); y1 = Math.max(y1, r.bottom);
      }
      if (x1 > x0) out[n] = [x0, y0, x1 - x0, y1 - y0];
    }
    post({t:'boxes', boxes: out});
  };
  setInterval(() => { if (Object.keys(T.widgets).length) T.boxes(); }, 1000);
  window.addEventListener('error', e => post({t:'error', name:'', message: String(e.message)}));
  post({t:'ready'});
})();
</script></body></html>"""


class _Messages(AppKit.NSObject):
    """Receives what the canvas page posts (ready / ok / error / boxes)."""

    def userContentController_didReceiveScriptMessage_(self, _controller: Any, message: Any) -> None:
        try:
            msg = json.loads(str(message.body()))
        except ValueError:
            return
        if self.on_message is not None:
            self.on_message(msg)

    userContentController_didReceiveScriptMessage_ = objc.selector(
        userContentController_didReceiveScriptMessage_, signature=b"v@:@@")
    on_message: Any = None


class Canvas:
    """A transparent web view over the screen for content the planner writes (HTML/CSS/JS): a
    timer, a score, a game. Created on first use, so sessions that never draw pay nothing.

    WebKit has no PyObjC wrapper in the `macos` extra, so the framework is loaded by path and
    the two block-taking methods used here get their metadata by hand."""

    RULES = json.dumps([{"trigger": {"url-filter": f"^{scheme}://"}, "action": {"type": "block"}}
                        for scheme in ("https?", "wss?", "ftp", "file")])

    def __init__(self, window: Any, emit_fn: Any) -> None:
        self.window, self.emit = window, emit_fn
        self.view: Any = None
        self.ready = False
        self.starting = False
        self.failed = ""
        self.queue: list[str] = []  # JavaScript waiting for the page
        self.boxes: dict[str, tuple[float, float, float, float]] = {}
        self._handler: Any = None

    def _start(self) -> None:
        if self.starting or self.view is not None or self.failed:
            return
        self.starting = True
        try:
            objc.loadBundle("WebKit", {}, bundle_path="/System/Library/Frameworks/WebKit.framework",
                            scan_classes=False)
            block = {"callable": {"retval": {"type": b"v"},
                                  "arguments": {0: {"type": b"^v"}, 1: {"type": b"@"}, 2: {"type": b"@"}}}}
            objc.registerMetaDataForSelector(
                b"WKContentRuleListStore",
                b"compileContentRuleListForIdentifier:encodedContentRuleList:completionHandler:",
                {"arguments": {4: block}})
            objc.registerMetaDataForSelector(
                b"WKWebView", b"evaluateJavaScript:completionHandler:", {"arguments": {3: block}})
            store = objc.lookUpClass("WKContentRuleListStore").defaultStore()
            store.compileContentRuleListForIdentifier_encodedContentRuleList_completionHandler_(
                "tezdive-canvas-no-network", self.RULES, self._rules_compiled)
        except Exception as e:  # noqa: BLE001
            self._fail(f"{type(e).__name__}: {e}")

    def _fail(self, why: str) -> None:
        self.failed, self.starting = why, False
        self.queue.clear()
        self.emit({"t": "canvas", "event": "error", "name": "", "message": f"the canvas could not start: {why}"})

    def _rules_compiled(self, rules: Any, error: Any) -> None:
        if rules is None:  # never run planner-written scripts without the network block
            self._fail(f"network block not available: {error}")
            return
        conf = objc.lookUpClass("WKWebViewConfiguration").alloc().init()
        controller = conf.userContentController()
        controller.addContentRuleList_(rules)
        self._handler = _Messages.alloc().init()
        self._handler.on_message = self._from_page
        controller.addScriptMessageHandler_name_(self._handler, "tezdive")
        content = self.window.contentView()
        view = objc.lookUpClass("WKWebView").alloc().initWithFrame_configuration_(content.bounds(), conf)
        view.setValue_forKey_(False, "drawsBackground")
        view.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        content.addSubview_(view)
        view.loadHTMLString_baseURL_(CANVAS_PAGE, None)
        self.view = view

    def _from_page(self, msg: dict[str, Any]) -> None:
        if msg.get("t") == "ready":
            self.ready, self.starting = True, False
            for code in self.queue:
                self.view.evaluateJavaScript_completionHandler_(code, None)
            self.queue.clear()
            return
        if msg.get("t") == "signal":  # the page wants TezDive to look now (see CanvasSignal)
            self.emit({"t": "signal", "name": str(msg.get("name") or "")[:60],
                       "data": str(msg.get("data") or "")[:2000], "state": str(msg.get("state") or "")[:2000],
                       "widget": str(msg.get("widget") or "")[:60]})
            return
        if msg.get("t") == "boxes":
            self.boxes = {str(k): tuple(float(v) for v in b) for k, b in (msg.get("boxes") or {}).items()
                          if isinstance(b, list) and len(b) == 4}
            return
        self.emit({"t": "canvas", "event": str(msg.get("t") or ""), "name": str(msg.get("name") or ""),
                   "message": str(msg.get("message") or "")[:300]})

    def _js(self, code: str) -> None:
        if self.failed:
            self.emit({"t": "canvas", "event": "error", "name": "", "message": self.failed})
            return
        if self.ready:
            self.view.evaluateJavaScript_completionHandler_(code, None)
        else:
            self.queue.append(code)
            self._start()

    def set(self, name: str, html: str, rect: list[float] | None) -> None:
        self._js(f"TezDive.set({json.dumps(name)}, {json.dumps(html)}, {json.dumps(rect)})")

    def run(self, code: str) -> None:
        self._js(f"TezDive.run({json.dumps(code)})")

    def place(self, name: str, rect: list[float]) -> None:
        if self.ready:
            self.view.evaluateJavaScript_completionHandler_(
                f"TezDive.place({json.dumps(name)}, {json.dumps(rect)})", None)

    def clear(self, name: str) -> None:
        if not name:
            self.boxes = {}
        else:
            self.boxes.pop(name, None)
        if self.ready:
            self.view.evaluateJavaScript_completionHandler_(f"TezDive.clear({json.dumps(name)})", None)
        else:
            self.queue.clear()


def _fade(layer: Any, to: float, seconds: float) -> None:
    with moving(seconds):
        layer.setOpacity_(to)


class Piece:
    """One small window of glass: a capsule, a card, the history. Its content is a layer laid
    out top-down; `frame` is where the glass is on the screen (top-left origin). On screen a
    blur sits behind the tint (the boards' backdrop-filter); pictures show the tint alone."""

    PAD = 34.0  # room round the glass for its shadow

    def __init__(self, ov: Overlay, level: int, name: str) -> None:
        self.ov, self.name = ov, name
        self.frame: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self.shown = False
        self.alpha = 0.0
        self.layer: Any = None
        self.buttons: list[tuple[dict[str, Any], tuple[float, float, float, float]]] = []
        self.on_press: Any = None
        self.win: Any = None
        self._host: Any = None
        self._effect: Any = None
        if not ov.look:
            self.win = panel(level, share=ov.share)
            view = self.win.contentView()
            self._host = AppKit.NSView.alloc().initWithFrame_(view.bounds())
            self._host.setWantsLayer_(True)
            self._host.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
            view.addSubview_(self._host)

    def set(self, layer: Any, w: float, h: float, radius: float, *, blur: bool = True,
            buttons: list[tuple[dict[str, Any], tuple[float, float, float, float]]] | None = None) -> None:
        """New content, `w` x `h`, its glass corner `radius`; `buttons` in content points."""
        self.layer = layer
        self.buttons = list(buttons or [])
        x, y, _w, _h = self.frame
        self.frame = (x, y, w, h)
        if self.win is None:
            return
        pad = self.PAD
        with moving(0):
            host = self._host.layer()
            host.setSublayers_([])
            layer.setAnchorPoint_(Quartz.CGPointMake(0, 0))
            layer.setPosition_(Quartz.CGPointMake(pad, pad))
            host.addSublayer_(layer)
        self._blur(w, h, radius, blur)
        for old in list(self._host.subviews()):
            old.removeFromSuperview()
        for spec, (bx, by, bw, bh) in self.buttons:
            b = _Button.alloc().initWithFrame_(AppKit.NSMakeRect(pad + bx, pad + h - by - bh, bw, bh))
            b.setTransparent_(True)
            b.setBordered_(False)
            b.setTitle_(spec["label"])
            b.setAccessibilityLabel_(spec["label"])
            b.spec, b.on_press = spec, self._pressed
            b.setTarget_(b)
            b.setAction_("pressed:")
            self._host.addSubview_(b)
        self.win.setIgnoresMouseEvents_(not self.buttons)
        self._sync(0.0)

    def _blur(self, w: float, h: float, radius: float, on: bool) -> None:
        view = self.win.contentView()
        if self._effect is None:
            self._effect = AppKit.NSVisualEffectView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 1, 1))
            self._effect.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
            self._effect.setState_(AppKit.NSVisualEffectStateActive)
            self._effect.setMaterial_(AppKit.NSVisualEffectMaterialPopover)
            self._effect.setWantsLayer_(True)
            view.addSubview_positioned_relativeTo_(self._effect, AppKit.NSWindowBelow, self._host)
        ov = self.ov
        self._effect.setHidden_(not on or ov.solid)
        self._effect.setAppearance_(AppKit.NSAppearance.appearanceNamed_(
            AppKit.NSAppearanceNameDarkAqua if ov.dark else AppKit.NSAppearanceNameAqua))
        self._effect.setFrame_(AppKit.NSMakeRect(self.PAD, self.PAD, w, h))
        self._effect.layer().setCornerRadius_(radius)
        self._effect.layer().setMasksToBounds_(True)

    def _pressed(self, b: Any) -> None:
        if self.on_press is not None:
            self.on_press(b.spec)

    def place(self, x: float, y: float, seconds: float = 0.0) -> None:
        _x, _y, w, h = self.frame
        self.frame = (x, y, w, h)
        self._sync(seconds)

    def _sync(self, seconds: float) -> None:
        if self.win is None:
            return
        x, y, w, h = self.frame
        pad = self.PAD
        rect = AppKit.NSMakeRect(x - pad, self.ov.h - (y + h) - pad, w + 2 * pad, h + 2 * pad)
        if seconds > 0 and self.shown and not self.ov.still:
            AppKit.NSAnimationContext.beginGrouping()
            AppKit.NSAnimationContext.currentContext().setDuration_(seconds)
            self.win.animator().setFrame_display_(rect, True)
            AppKit.NSAnimationContext.endGrouping()
        else:
            self.win.setFrame_display_(rect, True)

    def show(self, alpha: float = 1.0, seconds: float = 0.16) -> None:
        was = self.shown
        self.shown, self.alpha = True, alpha
        if self.win is None:
            return
        if not was:
            self.win.setAlphaValue_(0.0)
            self.win.orderFrontRegardless()
        self._alpha(alpha, seconds)

    def hide(self, seconds: float = 0.16) -> None:
        if not self.shown:
            return
        self.shown, self.alpha = False, 0.0
        if self.win is None:
            return
        self.win.setIgnoresMouseEvents_(True)
        self._alpha(0.0, seconds)
        win = self.win
        AppHelper.callLater(seconds + 0.02, lambda: None if self.shown else win.orderOut_(None))

    def set_alpha(self, alpha: float, seconds: float) -> None:
        if self.shown and abs(alpha - self.alpha) > 0.01:
            self.alpha = alpha
            self._alpha(alpha, seconds)

    def _alpha(self, alpha: float, seconds: float) -> None:
        if seconds > 0:
            AppKit.NSAnimationContext.beginGrouping()
            AppKit.NSAnimationContext.currentContext().setDuration_(seconds)
            self.win.animator().setAlphaValue_(alpha)
            AppKit.NSAnimationContext.endGrouping()
        else:
            self.win.setAlphaValue_(alpha)

    def hands_off(self) -> None:
        self.buttons = []
        if self._host is not None:
            for old in list(self._host.subviews()):
                old.removeFromSuperview()
            self.win.setIgnoresMouseEvents_(True)

    def contains(self, x: float, y: float, margin: float = 0.0) -> bool:
        fx, fy, fw, fh = self.frame
        return self.shown and fx - margin <= x <= fx + fw + margin and fy - margin <= y <= fy + fh + margin


class Overlay:
    def __init__(self, *, look: bool = False) -> None:
        """`look`: for pictures only: nothing is put on the screen or read from it, and the
        screen is a 14-inch MacBook Pro's (1512 x 982, a camera housing, a 37 menu bar)."""
        self.look = look
        self.share = bool(os.environ.get("TEZDIVE_OVERLAY_CAPTURABLE"))  # set only to photograph it
        self.dark = self.still = self.contrast = self.solid = False
        self._forced: dict[str, Any] = {}
        self._screen(None if not look else "notch")
        self._last_opt_down = 0.0

        # TezDive's pointer, the outline, the teaching tag and the ring: over everything, never captured
        self.win = self._full_window(AppKit.NSScreenSaverWindowLevel, capturable=False)
        self.root = self.win.contentView().layer() if self.win is not None else Quartz.CALayer.layer()
        # drawings, name tags and the canvas: under open menus, and in recordings
        self.paper = self._full_window(AppKit.NSPopUpMenuWindowLevel - 1, capturable=True)
        self.paper_root = self.paper.contentView().layer() if self.paper is not None else Quartz.CALayer.layer()
        for layer in (self.root, self.paper_root):
            layer.setFrame_(Quartz.CGRectMake(0, 0, self.w, self.h))
        self.canvas = Quartz.CALayer.layer()
        self.canvas.setFrame_(Quartz.CGRectMake(0, 0, self.w, self.h))
        self.paper_root.addSublayer_(self.canvas)
        self.drawings: dict[str, dict[str, Any]] = {}
        self.canvas_view = Canvas(self.paper, emit) if self.paper is not None else Canvas(None, emit)

        self.ring = Quartz.CALayer.layer()
        self.outline = Quartz.CALayer.layer()
        self.buddy = Quartz.CALayer.layer()  # its position is the pointer's tip
        self.buddy.setOpacity_(0.0)
        for layer in (self.ring, self.outline, self.buddy):
            self.root.addSublayer_(layer)
        self.tag: Any = None
        self._tag_box: tuple[float, float, float, float] | None = None

        status = AppKit.NSStatusWindowLevel + 1  # over the menu bar, under open menus
        self.right = Piece(self, status, "right")
        self.left = Piece(self, status, "left")
        self.float_orb = Piece(self, status, "orb")
        self.card = Piece(self, AppKit.NSPopUpMenuWindowLevel - 1, "card")
        self.history_piece = Piece(self, AppKit.NSPopUpMenuWindowLevel - 1, "history")
        self.card.on_press = self._pressed
        self.right.on_press = self._pressed

        self.msg: dict[str, Any] = {"state": "none"}
        self.bar = Bar("split")
        self.cap = Capsule()
        self.card_spec: Card | None = None
        self.history: list[dict[str, str]] = []
        self.on = False
        self.pose, self.out, self.pos = "normal", False, (self.w / 2, 12.0)
        self._token = 0
        self._teach_token = self._pose_token = 0
        self._shown_at = 0.0  # when the card's buttons appeared (they are dead for DEAD_S)
        self._card_key: Any = None
        self._dismissed: Any = None
        self._home, self._home_at = "", -1e9
        self._target: tuple[float, float, float, float] | None = None
        self._count: dict[str, Any] = {}
        self._words_at = 0.0
        self._rest_since = 0.0
        self._left_hist = 0.0
        self._watching = False
        self._held = 0.0  # seconds a light card's clock was stopped by the mouse
        self._number: Any = None
        self.room = MenuRoom(self.w, self.h, self._camera_area()) if not look else None
        self._fake_room = Room(menus_right=420.0, status_left=1250.0)
        self._looks()
        self._draw_buddy()
        if not look:
            self.room.start()
            self.win.orderFrontRegardless()
            self.paper.orderFrontRegardless()

    # ------------------------------------------------------------ screen and settings
    def _screen(self, fake: str | None) -> None:
        if fake == "notch":
            self.w, self.h, self.scale, self.menu_h = 1512.0, 982.0, 2.0, 37.0
            self.notch: tuple[float, float] | None = (663.5, 848.5)
            self.visible = (0.0, 37.0, 1512.0, 982.0 - 37.0 - 76.0)
            return
        if fake == "plain":
            self.w, self.h, self.scale, self.menu_h = 1440.0, 900.0, 2.0, 24.0
            self.notch = None
            self.visible = (0.0, 24.0, 1440.0, 900.0 - 24.0 - 70.0)
            return
        screen = AppKit.NSScreen.screens()[0]
        frame, vf = screen.frame(), screen.visibleFrame()
        self.w, self.h = frame.size.width, frame.size.height
        self.scale = screen.backingScaleFactor()
        self.menu_h = self.h - (vf.origin.y + vf.size.height)
        self.notch = None
        if screen.safeAreaInsets().top > 0:
            left, right = screen.auxiliaryTopLeftArea(), screen.auxiliaryTopRightArea()
            self.notch = (left.origin.x + left.size.width, right.origin.x)
            self.menu_h = max(self.menu_h, screen.safeAreaInsets().top)
        self.visible = (vf.origin.x, self.h - (vf.origin.y + vf.size.height), vf.size.width, vf.size.height)

    def _camera_area(self) -> tuple[float, float, float, float] | None:
        if self.notch is None:
            return None
        mid = sum(self.notch) / 2
        return (mid - 210.0, self.menu_h, 420.0, 110.0)

    def _full_window(self, level: int, *, capturable: bool) -> Any:
        if self.look:
            return None
        win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, self.w, self.h), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered,
            False)
        win.setLevel_(level)
        win.setOpaque_(False)
        win.setBackgroundColor_(AppKit.NSColor.clearColor())
        win.setIgnoresMouseEvents_(True)
        win.setHasShadow_(False)
        win.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
        if not capturable and not self.share:
            win.setSharingType_(AppKit.NSWindowSharingNone)
        win.contentView().setWantsLayer_(True)
        return win

    def _looks(self) -> bool:
        if self.look:
            new = tuple(bool(self._forced.get(k, False)) for k in ("dark", "reduce_motion", "contrast", "solid"))
        else:
            ws = AppKit.NSWorkspace.sharedWorkspace()
            name = AppKit.NSApp.effectiveAppearance().bestMatchFromAppearancesWithNames_(
                [AppKit.NSAppearanceNameAqua, AppKit.NSAppearanceNameDarkAqua])
            new = (bool(self._forced.get("dark", name == AppKit.NSAppearanceNameDarkAqua)),
                   bool(self._forced.get("reduce_motion", ws.accessibilityDisplayShouldReduceMotion())),
                   bool(self._forced.get("contrast", ws.accessibilityDisplayShouldIncreaseContrast())),
                   bool(self._forced.get("solid", ws.accessibilityDisplayShouldReduceTransparency())))
        changed = new != (self.dark, self.still, self.contrast, self.solid)
        self.dark, self.still, self.contrast, self.solid = new
        self.c = coral.colours(self.dark, solid=self.solid, contrast=self.contrast)
        return changed

    def _room(self) -> Room:
        return self.room.snapshot() if self.room is not None else self._fake_room

    # ------------------------------------------------------------ messages
    def _flip(self, x: float, y: float) -> Any:
        return Quartz.CGPointMake(x, self.h - y)

    def handle(self, msg: dict[str, Any]) -> None:
        t = msg.get("t")
        if t == "strip":
            self.show_state(msg)
        elif t == "history":
            self.history = [dict(h) for h in msg.get("items") or []]
            if self.history_piece.shown:
                self._show_history()
        elif t == "level":
            pass  # the caret no longer follows the voice (overlay-v3: a steady 2 x 14 caret)
        elif t == "point":
            self.point(float(msg["x"]), float(msg["y"]), bool(msg.get("press")))
        elif t == "pose":
            self.set_pose(str(msg.get("pose") or "normal"))
        elif t == "home":
            self.go_home()
        elif t == "outline":
            self.show_outline(*(float(msg[k]) for k in "xywh"), hold=False)
        elif t == "teach":
            self.teach(msg)
        elif t == "teach_off":
            self.teach_off()
        elif t == "hands_off":
            self.card.hands_off()
            self.right.hands_off()
            emit({"t": "hands_off", "n": msg.get("n")})
        elif t == "look":
            self._forced.update({k: v for k, v in msg.items() if k not in ("t", "screen", "room")})
            if self.look and msg.get("screen"):
                self._screen(str(msg["screen"]))
            if self.look and msg.get("room"):
                self._fake_room = Room(**msg["room"])
            self._looks()
            self._draw_buddy()
            self.show_state(dict(self.msg), force=True)
        elif t == "draw":
            self.draw(msg)
        elif t == "draw_move":
            self.draw_move(str(msg.get("id") or ""), float(msg["x"]), float(msg["y"]),
                           float(msg["w"]), float(msg["h"]))
        elif t == "draw_clear":
            self.draw_clear(str(msg.get("id") or ""))
            if not msg.get("id"):
                self.canvas_view.clear("")  # "clear everything" means the canvas too
        elif t == "canvas":
            rect = [float(msg[k]) for k in ("x", "y", "w", "h")] if "x" in msg else None
            self.canvas_view.set(str(msg.get("id") or "main"), str(msg.get("html") or ""), rect)
        elif t == "canvas_js":
            self.canvas_view.run(str(msg.get("code") or ""))
        elif t == "canvas_clear":
            self.canvas_view.clear(str(msg.get("id") or ""))
        elif t == "flood":  # test aid: fill the screen, to prove captures do not include us
            on = bool(msg.get("on"))
            self.root.setBackgroundColor_(Quartz.CGColorCreateGenericRGB(1, 0, 1, 1) if on else None)
        elif t == "quit":
            AppKit.NSApp.terminate_(None)

    # ------------------------------------------------------------ the state: capsule, card, ring
    def show_state(self, msg: dict[str, Any], *, force: bool = False) -> None:
        if not self.look and self._looks():
            force = True
        old, self.msg = self.msg, msg
        state = msg.get("state", "none")
        key = (state, msg.get("ref"), msg.get("n"), msg.get("phase"))
        same = key == (old.get("state"), old.get("ref"), old.get("n"), old.get("phase")) and not force
        self._token += 1
        if state == "words" and msg.get("text") != old.get("text"):
            self._words_at = time.monotonic()
        if self.room is not None and state not in ("none", "listening"):
            self.room.poke()
        # the strip says whether listening is on; its "Off" goodbye must not switch the capsule back on
        self.on = bool(msg["on"]) if "on" in msg else state not in ("none",)
        self._draw_capsule()
        self._draw_ring(msg, same)  # first: the countdown's label is placed by its ring
        self._draw_card(same)
        if not same and not self.look:
            self._announce(msg)
        hold = float(msg.get("hold") or 0.0)
        if hold > 0 and state != "countdown":
            AppHelper.callLater(hold, self._expire, self._token)
        if not self._watching and not self.look and state not in ("none",):
            self._watching = True
            AppHelper.callLater(0.1, self._watch)

    def _expire(self, token: int) -> None:
        if token != self._token:
            return
        if self.card_spec is not None and self.card_spec.light and self._mouse_on(self.card):
            AppHelper.callLater(0.5, self._expire, token)  # they are reading it: its clock stops
            return
        self.msg = {"state": "listening" if self.on else "none", "on": self.on}
        self._token += 1
        self._draw_capsule()
        self._draw_card(False)

    # ------------------------------------------------------------ the capsule
    def _answer_fits(self, msg: dict[str, Any], bar: Bar) -> bool:
        text = " ".join(str(msg.get("text") or "").split())
        room = bar.right_room if bar.mode in ("split", "middle") else 380.0
        return width_of(text, 13, 500) + 3 + 23 + 8 + 14 <= min(room, 380.0)

    def _draw_capsule(self) -> None:
        msg, room = self.msg, self._room()
        words_now = msg.get("state") == "words"
        bar = menu_bar(self.w, self.notch, room.menus_right, room.status_left, words=words_now,
                       menu_bar_shown=room.menu_bar_shown, desktop_under_camera=room.desktop_under_camera)
        if room.fullscreen is not None and self.notch is None:
            bar = Bar("drop", x=self.w / 2)
        self.bar = bar
        fits = self._answer_fits(msg, bar) if msg.get("state") == "answer" else True
        cap = coral.capsule(msg, answer_fits=fits)
        self.cap = cap
        if cap.empty or not self.on and msg.get("state") == "none":
            for p in (self.right, self.left, self.float_orb):
                p.hide(0.1 if self.still else 0.2)
            return
        if bar.mode == "split":
            self._capsule_right(cap, min(bar.right_room, 380.0), self.notch[1] + coral.FROM_CAMERA)
            if cap.words:
                self._capsule_left(cap, min(bar.left_room, 380.0), self.notch[0] - coral.FROM_CAMERA)
            else:
                self.left.hide()
            self.float_orb.hide()
        elif bar.mode in ("right", "left"):
            self._capsule_one(cap, min(bar.right_room if bar.mode == "right" else bar.left_room, 560.0),
                              coral.CAPSULE_H, coral.CAPSULE_ORB, coral.CAPSULE_STOP, 13.0,
                              at=bar.x if bar.mode == "right" else None,
                              right_end=self.notch[0] - coral.FROM_CAMERA if bar.mode == "left" else None)
            self.left.hide()
            self.float_orb.hide()
        elif bar.mode == "middle":
            self._capsule_one(cap, min(bar.right_room, 560.0), coral.NO_NOTCH_H, coral.NO_NOTCH_ORB, 16.0, 12.5,
                              centre=bar.x, top=max(1.0, (self.menu_h - coral.NO_NOTCH_H) / 2))
            self.left.hide()
            self.float_orb.hide()
        elif bar.mode == "float":
            self._capsule_float(cap, bar.x)
            self.left.hide()
        else:  # the drop: below the menu bar (or the top edge), folded to the orb when quiet
            top = (self.menu_h if room.menu_bar_shown else 0.0) + 6.0
            needs_you = msg.get("state") in ("question", "yes", "trouble", "countdown", "took_over")
            quiet = time.monotonic() - self._words_at > 2.0 and not needs_you
            one = Capsule(glyph=cap.glyph or "normal") if quiet else cap
            self._capsule_one(one, 560.0, coral.DROP_H, 24.0, coral.CAPSULE_STOP, 13.0, centre=bar.x, top=top)
            self.left.hide()
            self.float_orb.hide()

    def _right_sheet(self, cap: Capsule, room: float, h: float, orb_size: float, stop: float, size: float,
                     sheet: Sheet, x: float) -> tuple[float, tuple[float, float, float, float] | None]:
        """The orb, the step and the stop, from `x`. Returns (end x, stop button rect)."""
        c, mid = self.c, h / 2
        pad = (h - orb_size) / 2
        if cap.glyph:
            o = orb(orb_size, cap.glyph, c)
            if cap.breathe and not self.still:
                breathe = Quartz.CAKeyframeAnimation.animationWithKeyPath_("opacity")
                breathe.setValues_([1.0, 0.7, 1.0])
                breathe.setDuration_(4.0)
                breathe.setRepeatCount_(1e9)
                o.addAnimation_forKey_(breathe, "breathe")
            sheet.add(o, x + pad, mid - orb_size / 2)
            x += pad + orb_size
            if not cap.text:
                return x + pad, None
            x += 8.0
        else:
            x += 14.0
        stop_room = 10.0 + stop + 6.0 if cap.stop else 14.0
        hint_w = width_of(cap.hint, size, 500) + 6.0 if cap.hint else 0.0
        text = cut(cap.text, max(40.0, room - x - stop_room - hint_w), size, 500)
        x += sheet.text(text, x, mid, size, 500, c["text"])
        if cap.hint and room - x - stop_room >= hint_w:
            x += 6.0
            x += sheet.text(cap.hint, x, mid, size, 500, c["text2"])
        rect = None
        if cap.stop:
            x += 10.0
            sheet.add(stop_glyph(stop, c), x, mid - stop / 2)
            rect = (x - 3, mid - stop / 2 - 3, stop + 6, stop + 6)
            x += stop + 6.0
        else:
            x += 14.0 if cap.text else 0.0
        return x, rect

    def _words_sheet(self, cap: Capsule, room: float, h: float, size: float, sheet: Sheet, x: float,
                     pad: float = 14.0) -> float:
        """Your newest words that fit, older ones leaving from the outer end, then the caret."""
        c, mid = self.c, h / 2
        words = [w for w, _r in cap.words]
        space = width_of(" ", size, 500)
        limit = room - 2 * pad - (7.0 if cap.caret else 0.0)

        def fits(a: int, b: int, starts_cut: bool) -> bool:
            return width_of(("… " if starts_cut else "") + " ".join(words[a:b]), size, 500) <= limit

        dropped, lines = newest_lines(words, fits, most=1)
        first, last = lines[-1]
        x += pad
        if dropped or first:
            x += sheet.text("…", x, mid, size, 500, c["text2"]) + space
        colour = {"text": c["text"], "text2": c["text2"], "coral": c["coralText"]}
        for i, (word, role) in enumerate(cap.words[first:last]):
            x += sheet.text(word, x, mid, size, 500, colour[role]) + (space if i < last - first - 1 else 0.0)
        if cap.caret:
            x += 5.0
            sheet.rect(x, mid - 7, 2, 14, c["coral"], 1)
            x += 2.0
        return x + pad

    def _put_piece(self, piece: Piece, sheet: Sheet, w: float, h: float, x: float, y: float,
                   buttons: list[Any] | None = None, *, glass_on: bool = True) -> None:
        content = Sheet(self.scale)
        if glass_on:
            content.add(glass(w, h, h / 2, self.c), 0, 0, w, h)
        layer = content.layer(w, h)
        inner = sheet.layer(w, h)
        inner.setFrame_(Quartz.CGRectMake(0, 0, w, h))
        layer.addSublayer_(inner)
        was = piece.shown
        moved = piece.frame[:2] != (x, y)
        piece.set(layer, w, h, h / 2, blur=glass_on, buttons=buttons)
        piece.place(x, y, 0.18 if was and moved else 0.0)
        piece.show(1.0, 0.1 if self.still else 0.2)

    def _stop_button(self, rect: tuple[float, float, float, float] | None) -> list[Any]:
        if rect is None or self.look:
            return []
        return [({"label": "Stop TezDive", "do": "stop"}, rect)]

    def _capsule_right(self, cap: Capsule, room: float, x: float) -> None:
        h = coral.CAPSULE_H
        sheet = Sheet(self.scale)
        w, stop = self._right_sheet(cap, room, h, coral.CAPSULE_ORB, coral.CAPSULE_STOP, 13.0, sheet, 0.0)
        self._put_piece(self.right, sheet, w, h, x, max(1.0, (self.menu_h - h) / 2), self._stop_button(stop))

    def _capsule_left(self, cap: Capsule, room: float, right_end: float) -> None:
        h = coral.CAPSULE_H
        sheet = Sheet(self.scale)
        w = self._words_sheet(Capsule(words=cap.words, caret=cap.caret), room, h, 13.0, sheet, 0.0)
        self._put_piece(self.left, sheet, w, h, right_end - w, max(1.0, (self.menu_h - h) / 2))

    def _capsule_one(self, cap: Capsule, room: float, h: float, orb_size: float, stop: float, size: float, *,
                     at: float | None = None, right_end: float | None = None, centre: float | None = None,
                     top: float | None = None) -> None:
        """One piece: words, caret, then the orb, the step and the stop."""
        sheet = Sheet(self.scale)
        x = 0.0
        if cap.words:
            x = self._words_sheet(Capsule(words=cap.words, caret=cap.caret), room * 0.55, h, size, sheet, 0.0, 12.0)
            x -= 4.0
        w, rect = self._right_sheet(cap, room, h, orb_size, stop, size, sheet, x)
        y = top if top is not None else max(1.0, (self.menu_h - h) / 2)
        if at is not None:
            left = at
        elif right_end is not None:
            left = right_end - w
        else:
            left = (centre if centre is not None else self.w / 2) - w / 2
        self._put_piece(self.right, sheet, w, h, left, y, self._stop_button(rect))

    def _capsule_float(self, cap: Capsule, centre: float) -> None:
        """A's own look, only over bare desktop: the orb 8 below the camera, the capsule 6 under it."""
        size = coral.FLOAT_ORB
        sheet = Sheet(self.scale)
        sheet.add(orb(size, cap.glyph or "normal", self.c), 0, 0)
        self._put_piece(self.float_orb, sheet, size, size, centre - size / 2, self.menu_h + 8.0, glass_on=False)
        if not (cap.text or cap.words):
            self.right.hide()
            return
        h = coral.FLOAT_H
        body = Capsule(words=cap.words, caret=cap.caret, text=cap.text, hint=cap.hint, stop=cap.stop)
        self._capsule_one(body, 560.0, h, 0.0, coral.FLOAT_STOP, 13.0, top=self.menu_h + 8.0 + size + 6.0,
                          centre=centre)

    # ------------------------------------------------------------ the card
    def _draw_card(self, same: bool) -> None:
        msg = self.msg
        fits = self._answer_fits(msg, self.bar) if msg.get("state") == "answer" else True
        spec = coral.card(msg, answer_fits=fits)
        key = (msg.get("state"), msg.get("ref"), msg.get("n"), msg.get("phase"))
        if spec is None or key == self._dismissed:
            self.card_spec = None
            self.card.hide(0.16)
            return
        if spec.ring == "counting" and self._count.get("ref") == msg.get("ref") and self.card.shown and same:
            self.card_spec = spec
            self._set_number(spec.number)
            return
        layer, w, h, buttons, number = self._card_layer(spec)
        self.card_spec = spec
        new = key != self._card_key
        self._card_key = key
        if new:
            self._shown_at = time.monotonic()
        x, y = self._card_place(spec, w, h, new)
        self.card.set(layer, w, h, coral.CARD_RADIUS, buttons=buttons if not self.look else None)
        self._number = number
        was = self.card.shown
        self.card.place(x, y, 0.0)
        if not was:
            self.card.show(1.0, 0.1 if self.still else 0.22)

    def _card_layer(self, spec: Card) -> tuple[Any, float, float, list[Any], Any]:
        """The card's layers: (layer, w, h, buttons, the number's layer)."""
        c, sheet = self.c, Sheet(self.scale)
        top, side, bottom = spec.padding
        w = spec.width
        inner = w - 2 * side
        y = top
        sheet.add(orb(coral.HEADER_ORB, spec.glyph, c), side, y)
        sheet.text("TezDive", side + coral.HEADER_ORB + 7, y + coral.HEADER_ORB / 2, 12, 600, c["text2"])
        y += coral.HEADER_ORB + 8
        number_layer = None
        if spec.title:
            limit = inner - (width_of("10", 26, 600, True) + 12 if spec.number else 0)
            lines = wrap(spec.title, limit, 15, 600)
            if spec.number:
                number_layer, _up, _h = text_layer(spec.number, 26, 600, c["text"], self.scale, rounded=True)
                nw = width_of(spec.number, 26, 600, True)
                sheet.add(number_layer, side + inner - nw - 1, y - 4)
            for ln in lines:
                sheet.text(ln, side, y + 10, 15, 600, c["text"])
                y += 20
        if spec.body:
            more = "… more"
            lines = wrap(spec.body, inner, 15, 400, most=coral.ANSWER_LINES, more=more)
            for i, ln in enumerate(lines):
                if i == len(lines) - 1 and ln.endswith(more) and len(lines) == coral.ANSWER_LINES:
                    x = side + sheet.text(ln[: -len(more)], side, y + 10.5, 15, 400, c["text"])
                    sheet.text(more, x, y + 10.5, 14, 600, c["text2"])
                else:
                    sheet.text(ln, side, y + 10.5, 15, 400, c["text"])
                y += 21
        if spec.detail:
            y += 2
            for ln in wrap(spec.detail, inner, 13, 400):
                sheet.text(ln, side, y + 9, 13, 400, c["text2"])
                y += 18
        if spec.facts:
            y += 6
            label_w = max(width_of(a, 13, 400) for a, _b in spec.facts) + 12
            for label, value in spec.facts:
                main = label in ("To", "Cc", "Bcc", "Amount")
                sheet.text(label, side, y + 9, 13, 400, c["text2"])
                for ln in wrap(value, inner - label_w, 13, 600 if main else 400):
                    sheet.text(ln, side + label_w, y + 9, 13, 600 if main else 400, c["text"])
                    y += 18
                y += 2
        buttons: list[Any] = []
        if spec.rows:
            y -= 2
            for i, (name, more) in enumerate(spec.rows):
                if i:
                    sheet.rect(side, y, inner, 0.5, c["hairline"])
                row_h = 9 + (17 + 1 + 16 if more else 22) + 9
                sheet.rect(side + 4, y + (row_h - 22) / 2, 22, 22, c["badge"], 11)
                n = str(i + 1)
                sheet.text(n, side + 15 - width_of(n, 12, 600) / 2, y + row_h / 2, 12, 600, c["text"])
                tx = side + 4 + 22 + 12
                if more:
                    sheet.text(name, tx, y + 9 + 8.5, 14, 500, c["text"])
                    for k, ln in enumerate(wrap(more, inner - (tx - side), 12.5, 400)):
                        sheet.text(ln, tx, y + 9 + 18 + 8 + 16 * k, 12.5, 400, c["text2"])
                    row_h += 16 * (len(wrap(more, inner - (tx - side), 12.5, 400)) - 1)
                else:
                    for k, ln in enumerate(wrap(name, inner - (tx - side), 14, 500)):
                        sheet.text(ln, tx, y + row_h / 2 + 18 * k, 14, 500, c["text"])
                buttons.append((spec.buttons[i], (side - 6, y, inner + 12, row_h)))
                y += row_h
        if spec.hint:
            y += 8 if spec.rows else 4
            for ln in wrap(spec.hint, inner, 12.5, 400):
                sheet.text(ln, side, y + 8, 12.5, 400, c["text2"])
                y += 17
        plain = [b for b in spec.buttons if not b.get("row")]
        if plain:
            y += 12
            x = side + inner
            for b in reversed(plain):
                bw = button_size(b["label"])
                x -= bw
                button(sheet, b["label"], x, y, "main" if b.get("main") else "quiet" if b.get("quiet") else "other", c)
                buttons.append((b, (x, y, bw, 30)))
                x -= 8
            y += 30
        h = y + bottom
        content = Sheet(self.scale)
        content.add(glass(w, h, coral.CARD_RADIUS, c), 0, 0, w, h)
        layer = content.layer(w, h)
        inner_layer = sheet.layer(w, h)
        inner_layer.setFrame_(Quartz.CGRectMake(0, 0, w, h))
        layer.addSublayer_(inner_layer)
        return layer, w, h, buttons, number_layer

    def _set_number(self, n: str) -> None:
        if self._number is None:
            return
        layer, _up, _h = text_layer(n, 26, 600, self.c["text"], self.scale, rounded=True)
        with moving(0):
            self._number.setContents_(layer.contents())

    def _things(self, extra: list[tuple[float, float, float, float]] | None = None) -> list[Any]:
        """TezDive's own things a card keeps off: target, outline, teaching tag, drawings, canvas."""
        out = list(extra or [])
        if self._target is not None:
            out.append(self._target)
        if self._tag_box is not None:
            out.append(self._tag_box)
        for d in self.drawings.values():
            out.append(d["box"])
        out += list(self.canvas_view.boxes.values())
        return out

    def _faces(self) -> list[tuple[float, float, float, float]]:
        return [d["base"] for d in self.drawings.values() if d["spec"].get("shape") == "label"]

    def _mouse(self) -> tuple[float, float] | None:
        if self.look:
            return None
        p = AppKit.NSEvent.mouseLocation()
        return (p.x, self.h - p.y)

    def _card_place(self, spec: Card, w: float, h: float, new: bool, avoid_also: Any = None) -> tuple[float, float]:
        room = self._room()
        if spec.ring and self._count.get("ring") is not None:
            x, y, _w, _h = label_place(self._count["ring"], w, h, (0.0, 0.0, self.w, self.h),
                                       top_limit=self.menu_h + 8.0)
            return x, y
        if not new and self.card.shown:
            return self.card.frame[:2]
        options = homes(w, h, self.visible, self.menu_h, window=room.window, bars=room.bars)
        mouse = self._mouse()
        block = blockers(things=self._things(avoid_also), faces=self._faces(), mouse=mouse,
                         fullscreen=room.fullscreen)
        name, box = choose_home(options, block, last=self._home, last_at=self._home_at, now=time.monotonic(),
                                avoid=mouse if spec.buttons else None)
        self._home, self._home_at = name, time.monotonic()
        return box[0], box[1]

    def make_room(self, x: float, y: float, w: float, h: float) -> float:
        """TezDive is about to act or draw here: a card under it goes to the next free home, and
        a capsule over it steps aside for a moment. Returns how long that takes."""
        took = 0.0
        target = (x, y, w, h)
        # (the countdown's label is placed by its ring, which is the target itself)
        if self.card.shown and self.card_spec is not None and not self.card_spec.ring:
            fx, fy, fw, fh = self.card.frame
            if fx - 24 < x + w and x < fx + fw + 24 and fy - 24 < y + h and y < fy + fh + 24:
                self._home_at = -1e9  # not sticky: that home is taken now
                nx, ny = self._card_place(self.card_spec, fw, fh, True, avoid_also=[target])
                self.card.hide(0.12)
                self._shown_at = time.monotonic() + 0.12  # buttons dead for 0.4 again

                def back() -> None:
                    self.card.place(nx, ny)
                    self.card.show(1.0, 0.16)
                AppHelper.callLater(0.12, back)
                took = 0.12
        for p in (self.right, self.left):
            if p.shown and y < self.menu_h + 4 and p.contains(x + w / 2, y + h / 2, 12):
                p.set_alpha(0.0, 0.12)
                AppHelper.callLater(1.0, p.set_alpha, 1.0, 0.2)
                took = max(took, 0.12)
        return took

    # ------------------------------------------------------------ hover, Esc, history
    def _mouse_on(self, piece: Piece, margin: float = 0.0) -> bool:
        m = self._mouse()
        return m is not None and piece.contains(m[0], m[1], margin)

    def _watch(self) -> None:
        """Ten times a second while anything is up: see-through cards under the mouse, the
        history after a rest on the capsule, the drop folding away from the pointer."""
        now = time.monotonic()
        busy = self.right.shown or self.left.shown or self.card.shown or self.history_piece.shown or self.float_orb.shown
        if not busy:
            self._watching = False
            return
        spec = self.card_spec
        if self.card.shown and spec is not None and spec.light:
            self.card.set_alpha(0.12 if self._mouse_on(self.card) else 1.0, 0.12 if self._mouse_on(self.card) else 0.2)
        on_capsule = any(self._mouse_on(p) for p in (self.right, self.left, self.float_orb))
        if self.bar.mode == "drop" and self.right.shown:
            self.right.set_alpha(0.0 if self._mouse_on(self.right, 20) else 1.0, 0.16)
        elif on_capsule:
            if not self._rest_since:
                self._rest_since = now
            if now - self._rest_since >= coral.HISTORY_REST_S and not self.history_piece.shown and self.history:
                self._show_history()
        else:
            self._rest_since = 0.0
        if self.history_piece.shown:
            if on_capsule or self._mouse_on(self.history_piece):
                self._left_hist = now
            elif now - self._left_hist > 0.6:
                self.history_piece.hide(0.16)
        if self.bar.mode == "drop" and self.msg.get("state") == "words" and now - self._words_at > 2.0:
            self._draw_capsule()  # quiet for 2 s: the drop folds to the orb
        if self._count.get("phase") == "counting" and self.card_spec is not None and self.card_spec.ring == "counting":
            left = max(0.0, self._count["left"] - (now - self._count["at"]))
            n = str(coral.seconds(left))
            if n != self.card_spec.number:
                self.card_spec.number = n
                self._set_number(n)
                self.msg = {**self.msg, "left": left}
                self._draw_capsule()
                self._badge(n)
        AppHelper.callLater(0.1, self._watch)

    def _show_history(self) -> None:
        c, sheet = self.c, Sheet(self.scale)
        w, side = coral.WIDTHS["history"], 16.0
        inner = w - 2 * side
        y = 14.0
        sheet.add(orb(coral.HEADER_ORB, "normal", c), side, y)
        sheet.text("Today", side + coral.HEADER_ORB + 7, y + coral.HEADER_ORB / 2, 12, 600, c["text2"])
        y += coral.HEADER_ORB + 6
        for i, item in enumerate(reversed(self.history)):  # newest first
            said = wrap(item.get("said", ""), inner, 14, 400, most=3)
            reply = wrap(item.get("reply", ""), inner, 13, 400, most=4) if item.get("reply") else []
            tall = 10 + 19 * len(said) + 18 * len(reply) + 10
            if y + tall > 420 - 10:
                break
            if i:
                sheet.rect(side, y, inner, 0.5, c["hairline"])
            y += 10
            for ln in said:
                sheet.text(ln, side, y + 9.5, 14, 400, c["text"])
                y += 19
            for ln in reply:
                sheet.text(ln, side, y + 9, 13, 400, c["text2"])
                y += 18
            y += 10
        h = y + 6
        content = Sheet(self.scale)
        content.add(glass(w, h, coral.CARD_RADIUS, c), 0, 0, w, h)
        layer = content.layer(w, h)
        inner_layer = sheet.layer(w, h)
        inner_layer.setFrame_(Quartz.CGRectMake(0, 0, w, h))
        layer.addSublayer_(inner_layer)
        mid = sum(self.notch) / 2 if self.notch else self.w / 2
        self.history_piece.set(layer, w, h, coral.CARD_RADIUS)
        self.history_piece.place(mid - w / 2, self.menu_h + 8.0)
        self.history_piece.show(1.0, 0.1 if self.still else 0.2)
        self._left_hist = time.monotonic()

    def on_key(self, event: Any) -> None:
        """Esc closes a card without buttons (the key still reaches the app in front)."""
        if event.keyCode() != ESC_KEYCODE:
            return
        spec = self.card_spec
        if self.card.shown and spec is not None and spec.light and not spec.ring:
            m = self.msg
            self._dismissed = (m.get("state"), m.get("ref"), m.get("n"), m.get("phase"))
            self.card_spec = None
            self.card.hide(0.16)

    # ------------------------------------------------------------ the countdown ring
    def _ring_path(self, r: Any) -> Any:
        """From 12 o'clock (top centre), clockwise on the screen, in layer coordinates."""
        x, y, w, h = r.box
        ly = self.h - (y + h)
        path = Quartz.CGPathCreateMutable()
        if r.shape == "round":
            cx, cy, rad = x + w / 2, ly + h / 2, w / 2
            Quartz.CGPathAddArc(path, None, cx, cy, rad, math.pi / 2, math.pi / 2 - 2 * math.pi, True)
            return path
        rad = h / 2
        cx, top, bottom, left, right = x + w / 2, ly + h, ly, x, x + w
        Quartz.CGPathMoveToPoint(path, None, cx, top)
        Quartz.CGPathAddLineToPoint(path, None, right - rad, top)
        Quartz.CGPathAddArc(path, None, right - rad, ly + rad, rad, math.pi / 2, -math.pi / 2, True)
        Quartz.CGPathAddLineToPoint(path, None, left + rad, bottom)
        Quartz.CGPathAddArc(path, None, left + rad, ly + rad, rad, -math.pi / 2, -3 * math.pi / 2, True)
        Quartz.CGPathAddLineToPoint(path, None, cx, top)
        return path

    def _draw_ring(self, msg: dict[str, Any], same: bool) -> None:
        if msg.get("state") != "countdown" or not msg.get("target"):
            if self._count:
                _fade(self.ring, 0.0, 0.16)
                self._count = {}
            return
        phase = msg.get("phase")
        left, total = float(msg.get("left") or 0.0), max(0.1, float(msg.get("total") or 10.0))
        r = ring(tuple(float(v) for v in msg["target"]))
        new = self._count.get("ref") != msg.get("ref") or self._count.get("phase") != phase
        if same and not new and phase == "counting" and abs(self._count.get("left", 0) - left) < 0.6:
            return  # the same count, still in step with the clock: leave the animation alone
        self._count = {"ref": msg.get("ref"), "phase": phase, "left": left, "at": time.monotonic(), "ring": r,
                       "total": total}
        c = self.c
        path = self._ring_path(r)
        with moving(0):
            self.ring.setSublayers_([])
            self.ring.setOpacity_(1.0)
            for colour, wide in ((c["halo"], 7.0), (c["track"], 4.0)):
                s = Quartz.CAShapeLayer.layer()
                s.setPath_(path)
                s.setFillColor_(None)
                s.setStrokeColor_(col(colour))
                s.setLineWidth_(wide)
                self.ring.addSublayer_(s)
            arc = Quartz.CAShapeLayer.layer()
            arc.setPath_(path)
            arc.setFillColor_(None)
            arc.setStrokeColor_(col(c["text"] if phase == "paused" else c["coral"]))
            arc.setLineWidth_(4.0)
            arc.setLineCap_("round")
            frac = min(1.0, left / total)
            arc.setStrokeEnd_(1.0 if self.still or phase == "done" else frac)
            self.ring.addSublayer_(arc)
        self._arc = arc
        if phase == "counting" and not self.still:
            drain = Quartz.CABasicAnimation.animationWithKeyPath_("strokeEnd")
            drain.setFromValue_(frac)
            drain.setToValue_(0.0)
            drain.setDuration_(max(0.01, left))
            drain.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithName_("linear"))
            drain.setFillMode_("forwards")  # it stays empty at the end (the model keeps `frac`, for pictures)
            drain.setRemovedOnCompletion_(False)
            arc.addAnimation_forKey_(drain, "drain")
        elif phase == "done" and not self.still:
            close = Quartz.CABasicAnimation.animationWithKeyPath_("strokeEnd")
            close.setFromValue_(frac)
            close.setToValue_(1.0)
            close.setDuration_(0.12)
            arc.addAnimation_forKey_(close, "close")
        if phase == "counting" and self.still:
            self._badge(str(coral.seconds(left)))
        if phase in ("done", "cancelled") and not self.look:
            ref = msg.get("ref")
            AppHelper.callLater(0.6 if phase == "done" else 0.0,
                                lambda: _fade(self.ring, 0.0, 0.16) if self._count.get("ref") == ref else None)

    def _badge(self, n: str) -> None:
        """Reduce Motion: a still, full ring and the seconds in a 24 coral badge at its top right."""
        if not self.still or not self._count.get("ring"):
            return
        r, c = self._count["ring"], self.c
        x, y, w, _h = r.box
        for old in [s for s in (self.ring.sublayers() or []) if s.name() == "badge"]:
            old.removeFromSuperlayer()
        badge = Quartz.CALayer.layer()
        badge.setName_("badge")
        badge.setBounds_(Quartz.CGRectMake(0, 0, 24, 24))
        badge.setCornerRadius_(12)
        badge.setBackgroundColor_(col(c["coral"]))
        badge.setBorderColor_(col((1, 1, 1)))
        badge.setBorderWidth_(2.0)
        badge.setPosition_(self._flip(x + w - 4, y + 4))
        t, _up, _th = text_layer(n, 13, 700, c["onCoral"], self.scale)
        t.setPosition_(Quartz.CGPointMake(12.5, 12))
        badge.addSublayer_(t)
        with moving(0):
            self.ring.addSublayer_(badge)

    # ------------------------------------------------------------ buttons
    def _pressed(self, spec: dict[str, Any]) -> None:
        ev = AppKit.NSApp.currentEvent()
        cg = ev.CGEvent() if ev is not None and ev.type() in (1, 2) else None
        if cg is not None and Quartz.CGEventGetIntegerValueField(cg, MARKER_FIELD) == MARKER:
            return  # TezDive's own click must never answer TezDive's question
        do, value = str(spec.get("do") or ""), str(spec.get("value") or "")
        if do == "stop":
            emit({"t": "click", "do": "stop", "value": "", "ref": ""})
            return
        if time.monotonic() - self._shown_at < DEAD_S or str(spec.get("ref") or "") != str(self.msg.get("ref") or ""):
            return
        if do == "open":
            if value.startswith("x-apple.systempreferences:"):
                AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(value))
            return
        self.card.hands_off()  # first, so that nothing is in the way of what it allows; and once only
        if do not in ("resume",):
            self.card_spec = None
            self.card.hide(0.12)
            self._dismissed = self._card_key
        emit({"t": "click", "do": do, "value": value, "ref": str(spec.get("ref") or "")})

    def _announce(self, msg: dict[str, Any]) -> None:
        """For VoiceOver (says nothing when it is off). Steps and their own words are not read."""
        text = coral.announcement(msg)
        if not text or self.card.win is None:
            return
        AppKit.NSAccessibilityPostNotificationWithUserInfo(
            self.card.win, AppKit.NSAccessibilityAnnouncementRequestedNotification, {
                AppKit.NSAccessibilityAnnouncementKey: text,
                AppKit.NSAccessibilityPriorityKey: 90 if msg.get("state") in ("yes", "countdown") else 50})

    # ------------------------------------------------------------ the second pointer
    def _seat_at(self) -> tuple[float, float]:
        """Where the pointer goes home: the orb in the capsule."""
        p = self.float_orb if self.float_orb.shown else self.right
        if p.shown:
            x, y, _w, h = p.frame
            return x + h / 2, y + h / 2
        return ((self.notch[1] + 20) if self.notch else self.w / 2), self.menu_h / 2

    def _draw_buddy(self) -> None:
        with moving(0):
            self.buddy.setSublayers_([])
            box = coral.SCREEN_POINTER
            g = pointer_layer(box, self.pose if self.pose != "fallen" else "normal", self.c, rear=True)
            s = box / 26.0
            tip = ((coral.TIP[0] + 2) * s, box - (coral.TIP[1] + 2) * s)
            g.setAnchorPoint_(Quartz.CGPointMake(tip[0] / box, tip[1] / box))
            g.setPosition_(Quartz.CGPointMake(0, 0))
            self.buddy.addSublayer_(g)

    def _fly(self, x: float, y: float, least: float = 0.0) -> float:
        x0, y0 = self.pos
        self.pos = (x, y)
        a, b = self._flip(x0, y0), self._flip(x, y)
        with moving(0):
            self.buddy.setPosition_(b)
            self.buddy.setOpacity_(1.0)
        far = math.hypot(x - x0, y - y0)
        if self.still:
            fade = Quartz.CABasicAnimation.animationWithKeyPath_("opacity")
            fade.setFromValue_(0.0)
            fade.setDuration_(0.1)
            self.buddy.addAnimation_forKey_(fade, "fly")
            return 0.1
        if far < 1:
            return 0.0
        took = max(least, min(0.32, 0.18 + far / 10000))
        bend = min(40.0, far * 0.08)
        path = Quartz.CGPathCreateMutable()
        Quartz.CGPathMoveToPoint(path, None, a.x, a.y)
        nx, ny = -(b.y - a.y) / far, (b.x - a.x) / far  # to the left of travel
        Quartz.CGPathAddQuadCurveToPoint(path, None, (a.x + b.x) / 2 + nx * bend, (a.y + b.y) / 2 + ny * bend, b.x, b.y)
        go = Quartz.CAKeyframeAnimation.animationWithKeyPath_("position")
        go.setPath_(path)
        go.setDuration_(took)
        go.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithControlPoints____(0.3, 0.1, 0.2, 1.0))
        self.buddy.addAnimation_forKey_(go, "fly")
        # your pointer, outlined behind, trails by 60 ms and settles
        if self.buddy.sublayers():
            rear = self.buddy.sublayers()[0].sublayers()[0]
            lag = Quartz.CABasicAnimation.animationWithKeyPath_("transform.translation")
            lag.setFromValue_(AppKit.NSValue.valueWithSize_(AppKit.NSMakeSize(-(b.x - a.x) * 0.06, -(b.y - a.y) * 0.06)))
            lag.setToValue_(AppKit.NSValue.valueWithSize_(AppKit.NSMakeSize(0, 0)))
            lag.setDuration_(took + 0.25)
            lag.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithControlPoints____(0.2, 0.8, 0.2, 1.0))
            rear.addAnimation_forKey_(lag, "trail")
        return took

    def point(self, x: float, y: float, press: bool) -> None:
        x, y = min(max(x, 0.0), self.w), min(max(y, 0.0), self.h)
        self._target = (x - 12, y - 12, 24, 24)
        wait = self.make_room(x - 4, y - 4, 30, 32)
        if not self.out:
            self.pos, self.out = self._seat_at(), True
        took = self._fly(x, y, least=wait + 0.02 if wait else 0.0)
        if press and not self.still:
            down = Quartz.CAKeyframeAnimation.animationWithKeyPath_("transform.scale")
            down.setValues_([1.0, 0.84, 1.0])
            down.setKeyTimes_([0.0, 0.45, 1.0])
            down.setDuration_(0.2)
            down.setBeginTime_(Quartz.CACurrentMediaTime() + took)
            self.buddy.addAnimation_forKey_(down, "press")

    def go_home(self) -> None:
        self._target = None
        if not self.out:
            return
        took = self._fly(*self._seat_at()) if not self.still else 0.0
        self.out = False

        def landed() -> None:
            if not self.out:
                _fade(self.buddy, 0.0, 0.1)
        AppHelper.callLater(took, landed)

    def set_pose(self, pose: str) -> None:
        self.pose = pose
        self._pose_token += 1
        self._draw_buddy()
        with moving(0 if self.still else 0.25):
            turn = Quartz.CATransform3DMakeRotation(math.radians(-38), 0, 0, 1) if pose == "fallen" and not self.still \
                else Quartz.CATransform3DIdentity
            self.buddy.setTransform_(turn)
            self.buddy.setOpacity_(1.0 if self.out else 0.0)
        if pose == "hollow":
            AppHelper.callLater(3.0, self._fade_pose, self._pose_token)

    def _fade_pose(self, token: int) -> None:
        if token == self._pose_token and self.out:
            _fade(self.buddy, 0.4, 0.3)

    # ------------------------------------------------------------ outline and teaching
    def show_outline(self, x: float, y: float, w: float, h: float, *, hold: bool) -> None:
        """Coral round a control, 4 outside it, on a white halo. `hold`: it draws itself round
        and stays (teaching); otherwise it is there for a moment (TezDive is acting on it)."""
        self._target = (x, y, w, h)
        self.make_room(x - 7, y - 7, w + 14, h + 14)
        rect = Quartz.CGRectMake(x - 4, self.h - (y + h) - 4, w + 8, h + 8)
        radius = min(10.0, rect.size.height / 2, rect.size.width / 2)
        path = Quartz.CGPathCreateWithRoundedRect(rect, radius, radius, None)
        with moving(0):
            self.outline.setSublayers_([])
            self.outline.setOpacity_(1.0)
            for colour, wide in ((self.c["halo"], 6.0), (self.c["coral"], 2.5)):
                s = Quartz.CAShapeLayer.layer()
                s.setPath_(path)
                s.setFillColor_(None)
                s.setStrokeColor_(col(colour))
                s.setLineWidth_(wide)
                if hold and not self.still:
                    grow = Quartz.CABasicAnimation.animationWithKeyPath_("strokeEnd")
                    grow.setFromValue_(0.0)
                    grow.setDuration_(0.26)
                    s.addAnimation_forKey_(grow, "show")
                self.outline.addSublayer_(s)
        if not hold and not self.look:  # (pictures show it at the moment of acting)
            self.outline.removeAllAnimations()
            anim = Quartz.CAKeyframeAnimation.animationWithKeyPath_("opacity")
            anim.setValues_([1.0, 1.0, 0.0])
            anim.setKeyTimes_([0.0, 0.24 / 0.39, 1.0])
            anim.setDuration_(0.39)
            with moving(0):
                self.outline.setOpacity_(0.0)
            self.outline.addAnimation_forKey_(anim, "show")

    def _glass_tag(self, text: str, *, dot: tuple[float, ...] | None = None, above: str = "",
                   size: float = 14.0, weight: int = 600, limit: float = 300.0) -> tuple[Any, float, float]:
        """A glass label: a name tag (dot and name, 30 tall) or the teaching tag. Anchor: bottom left."""
        c, sheet = self.c, Sheet(self.scale)
        lines = wrap(text, limit, size, weight)
        pad_l = 11.0 if dot else 13.0
        x0 = pad_l + (15.0 if dot else 0.0)
        tw = max([width_of(ln, size, weight) for ln in lines] + ([width_of(above, 11, 600)] if above else []))
        line_h = size + 5
        h = max(30.0, 7 + (15 if above else 0) + line_h * len(lines) + 7)
        w = x0 + tw + 14.0
        y = (h - line_h * len(lines) - (15 if above else 0)) / 2
        if above:
            sheet.text(above, x0, y + 7, 11, 600, c["text2"])
            y += 15
        if dot:
            sheet.rect(pad_l, h / 2 - 3.5 if len(lines) == 1 else y + line_h / 2 - 3.5, 7, 7, (*dot[:3], 1.0), 3.5)
        for ln in lines:
            sheet.text(ln, x0, y + line_h / 2, size, weight, c["text"])
            y += line_h
        content = Sheet(self.scale)
        content.add(glass(w, h, min(15.0, h / 2) if len(lines) == 1 and not above else 12.0, c), 0, 0, w, h)
        layer = content.layer(w, h)
        inner = sheet.layer(w, h)
        inner.setFrame_(Quartz.CGRectMake(0, 0, w, h))
        layer.addSublayer_(inner)
        return layer, w, h

    def teach(self, msg: dict[str, Any]) -> None:
        self.teach_off()
        token = self._teach_token
        text = str(msg.get("text") or "")
        if "x" in msg:
            x, y, w, h = (float(msg[k]) for k in "xywh")
            if w > 0:
                self.show_outline(x, y, w, h, hold=True)
        else:
            x, y, w, h = self.w / 2, self.menu_h + 200, 0.0, 0.0
        tag, tw, th = self._glass_tag(text, above=f"Step {msg.get('step')}" if msg.get("step") else "",
                                      size=13, weight=500)
        left = min(max(8.0, x + w - tw + 4 if x > self.w / 2 else x - 4), self.w - tw - 8)
        below = y + h + 8 + 4 + th < self.h - 8
        top = y + h + 4 + 8 if below else y - 4 - 8 - th
        tag.setPosition_(Quartz.CGPointMake(left, self.h - top - th))
        self.root.insertSublayer_below_(tag, self.buddy)
        self.tag = tag
        self._tag_box = (left, top, tw, th)
        # the pointer waits beside the control, never on it, so that it can be clicked
        if not self.out:
            self.pos, self.out = self._seat_at(), True
        self._fly(min(x + w + 2, self.w - 24), min(y + h - 2, self.h - 28))
        AppHelper.callLater(4.0, self._dip, token)

    def _dip(self, token: int) -> None:
        if token != self._teach_token or self.tag is None:
            return
        if not self.still:
            dip = Quartz.CABasicAnimation.animationWithKeyPath_("transform.translation")
            dip.setToValue_(AppKit.NSValue.valueWithSize_(AppKit.NSMakeSize(-4.2, 4.2)))
            dip.setDuration_(0.2)
            dip.setAutoreverses_(True)
            self.buddy.addAnimation_forKey_(dip, "dip")
        AppHelper.callLater(6.0, self._dip, token)

    def teach_off(self) -> None:
        self._teach_token += 1
        if self.tag is not None:
            self.tag.removeFromSuperlayer()
            self.tag = None
        self._tag_box = None
        self.outline.removeAllAnimations()
        self.outline.setOpacity_(0.0)

    # ------------------------------------------------------------ free drawing (captured)
    def _stroke(self, path: Any, colour: str, wide: float = 5.0, fill: bool = False) -> Any:
        """A line in the colour on a white halo, so it shows on any background."""
        both = Quartz.CALayer.layer()
        for line, w in (((1.0, 1.0, 1.0), wide + 3.0), (PALETTE[colour], wide)):
            layer = Quartz.CAShapeLayer.layer()
            layer.setPath_(path)
            layer.setStrokeColor_(col(line, 0.95 if line == (1.0, 1.0, 1.0) else 1.0))
            layer.setFillColor_(col(PALETTE[colour]) if fill else None)
            layer.setLineWidth_(w)
            layer.setLineCap_("round")
            layer.setLineJoin_("round")
            if not self.still:
                draw = Quartz.CABasicAnimation.animationWithKeyPath_("strokeEnd")
                draw.setFromValue_(0.0)
                draw.setDuration_(0.3)
                layer.addAnimation_forKey_(draw, "draw")
            both.addSublayer_(layer)
        return both

    def _build(self, spec: dict[str, Any]) -> tuple[Any, tuple[float, float, float, float]]:
        """The layers for one drawing (origin bottom left) and the box it covers (top left)."""
        shape = str(spec.get("shape") or "box")
        colour = str(spec.get("colour") or "") or DEFAULT_DRAW_COLOUR
        colour = colour if colour in PALETTE else DEFAULT_DRAW_COLOUR
        text = str(spec.get("text") or "")
        x, y, w, h = (float(spec.get(k) or 0.0) for k in ("x", "y", "w", "h"))
        ly = self.h - (y + h)  # bottom edge of the target in layer coordinates
        cx, cy = x + w / 2, ly + h / 2
        group = Quartz.CALayer.layer()
        group.setFrame_(Quartz.CGRectMake(0, 0, self.w, self.h))
        tag_at: tuple[float, float] | None = None  # bottom-left corner for the text tag
        tag_w = tag_h = 0.0
        tag = None
        covers = [(x, y, w, h)]
        if text:
            tag, tag_w, tag_h = self._glass_tag(text, dot=PALETTE[colour], limit=238.0)

        if shape == "circle":
            pad = max(8.0, 0.18 * max(w, h))
            rw, rh = max(w, 26.0) + 2 * pad, max(h, 26.0) + 2 * pad
            path = Quartz.CGPathCreateMutable()
            for i in range(41):  # one stroke from the top round to 30 degrees past it, ending inside
                turn, inwards = math.radians(90 - 390 * i / 40), 10 * max(0.0, (i - 28) / 12)
                px = cx + (rw / 2 - inwards) * math.cos(turn)
                py = cy + (rh / 2 - inwards) * math.sin(turn)
                (Quartz.CGPathMoveToPoint if i == 0 else Quartz.CGPathAddLineToPoint)(path, None, px, py)
            group.addSublayer_(self._stroke(path, colour))
            covers.append((cx - rw / 2, y + h / 2 - rh / 2, rw, rh))
            tag_at = (cx - tag_w / 2, cy - rh / 2 - tag_h - 6)
        elif shape == "underline":
            path = Quartz.CGPathCreateMutable()
            Quartz.CGPathMoveToPoint(path, None, x, ly - 4)
            Quartz.CGPathAddLineToPoint(path, None, x + max(w, 20.0), ly - 4)
            group.addSublayer_(self._stroke(path, colour))
            tag_at = (x, ly - 10 - tag_h)
        elif shape == "arrow":
            start = spec.get("from")
            if start:
                sx, sy = float(start[0]), self.h - float(start[1])
            else:  # come in from the side with more room, towards the middle of the screen
                dx = -1.0 if cx > self.w / 2 else 1.0
                dy = 1.0 if cy < self.h / 2 else -1.0
                reach = 110.0 + max(w, h) / 2
                sx, sy = cx + dx * reach, cy + dy * reach * 0.75
            vx, vy = cx - sx, cy - sy
            dist = max(1.0, (vx * vx + vy * vy) ** 0.5)
            ux, uy = vx / dist, vy / dist
            gap = min(dist * 0.5, max(w, h) / 2 + 8.0)
            ex, ey = cx - ux * gap, cy - uy * gap
            length = math.hypot(ex - sx, ey - sy)
            mx, my = (sx + ex) / 2 - uy * length * 0.24, (sy + ey) / 2 + ux * length * 0.24  # bends by 12%
            path = Quartz.CGPathCreateMutable()
            Quartz.CGPathMoveToPoint(path, None, sx, sy)
            Quartz.CGPathAddQuadCurveToPoint(path, None, mx, my, ex, ey)
            back = math.atan2(my - ey, mx - ex)  # the way the line came
            for side in (0.55, -0.55):
                Quartz.CGPathMoveToPoint(path, None, ex + 24 * math.cos(back + side), ey + 24 * math.sin(back + side))
                Quartz.CGPathAddLineToPoint(path, None, ex, ey)
            group.addSublayer_(self._stroke(path, colour))
            covers.append((min(sx, ex), self.h - max(sy, ey), abs(ex - sx), abs(ey - sy)))
            tag_at = (sx - tag_w / 2, sy + (6 if sy > ey else -tag_h - 6))
        elif shape == "line":
            pts = [(float(px), self.h - float(py)) for px, py in (spec.get("points") or [])]
            if len(pts) >= 2:
                path = Quartz.CGPathCreateMutable()
                Quartz.CGPathMoveToPoint(path, None, *pts[0])
                for i in range(1, len(pts) - 1):  # smooth: curve through the midpoints
                    mx, my = (pts[i][0] + pts[i + 1][0]) / 2, (pts[i][1] + pts[i + 1][1]) / 2
                    Quartz.CGPathAddQuadCurveToPoint(path, None, pts[i][0], pts[i][1], mx, my)
                Quartz.CGPathAddLineToPoint(path, None, *pts[-1])
                group.addSublayer_(self._stroke(path, colour))
                xs, ys = [p[0] for p in pts], [self.h - p[1] for p in pts]
                covers.append((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)))
                tag_at = (pts[-1][0] + 8, pts[-1][1] - tag_h / 2)
        elif shape == "label":
            # a name tag: a glass capsule with a coral dot, 10 above the head it names
            top = ly + h
            below = top + 10 + tag_h > self.h - 30  # no room above: hang it underneath
            tag_at = (cx - tag_w / 2, ly - 10 - tag_h) if below else (cx - tag_w / 2, top + 10)
        elif shape == "highlight":
            mark = Quartz.CALayer.layer()
            mark.setFrame_(Quartz.CGRectMake(x, ly, max(w, 12.0), max(h, 12.0)))
            mark.setCornerRadius_(4.0)
            mark.setBackgroundColor_(col(PALETTE[colour], 0.32))
            group.addSublayer_(mark)
            tag_at = (x, ly - 6 - tag_h)
        else:  # box
            pad = 5.0
            rect = Quartz.CGRectMake(x - pad, ly - pad, max(w, 12.0) + 2 * pad, max(h, 12.0) + 2 * pad)
            radius = min(10.0, min(rect.size.width, rect.size.height) / 2)
            group.addSublayer_(self._stroke(Quartz.CGPathCreateWithRoundedRect(rect, radius, radius, None), colour,
                                            wide=3.0))
            tag_at = (x - pad, ly + max(h, 12.0) + pad + 6)

        if tag is not None and tag_at is not None:
            tx = min(max(8.0, tag_at[0]), self.w - tag_w - 8)
            ty = min(max(8.0, tag_at[1]), self.h - tag_h - 30)
            tag.setPosition_(Quartz.CGPointMake(tx, ty))
            group.addSublayer_(tag)
            covers.append((tx, self.h - ty - tag_h, tag_w, tag_h))
        xs = [b[0] for b in covers] + [b[0] + b[2] for b in covers]
        ys = [b[1] for b in covers] + [b[1] + b[3] for b in covers]
        return group, (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    def draw(self, spec: dict[str, Any]) -> None:
        did = str(spec.get("id") or f"d{len(self.drawings) + 1}")
        old = self.drawings.pop(did, None)
        if old is not None:
            old["layer"].removeFromSuperlayer()
        layer, box = self._build(spec)
        self.canvas.addSublayer_(layer)
        self.drawings[did] = {"spec": dict(spec), "layer": layer, "box": box,
                              "base": tuple(float(spec.get(k) or 0.0) for k in ("x", "y", "w", "h"))}
        self.make_room(*box)

    def draw_move(self, did: str, x: float, y: float, w: float, h: float) -> None:
        """The thing a drawing is attached to moved (a face on camera): follow it. A small move
        slides the existing layers; a change of size redraws them."""
        d = self.drawings.get(did)
        if d is None:
            self.canvas_view.place(did, [x, y, w, h])  # a canvas widget attached to a face
            return
        bx, by, bw, bh = d["base"]
        if abs(w - bw) > 0.18 * max(bw, 1.0) or abs(h - bh) > 0.18 * max(bh, 1.0):
            spec = dict(d["spec"], x=x, y=y, w=w, h=h)
            Quartz.CATransaction.begin()
            Quartz.CATransaction.setDisableActions_(True)
            d["layer"].removeFromSuperlayer()
            layer, box = self._build(spec)
            self.canvas.addSublayer_(layer)
            Quartz.CATransaction.commit()
            d.update(spec=spec, layer=layer, base=(x, y, w, h), box=box)
            return
        dx, dy = (x + w / 2) - (bx + bw / 2), (y + h / 2) - (by + bh / 2)
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setAnimationDuration_(0.12)
        d["layer"].setPosition_(Quartz.CGPointMake(self.w / 2 + dx, self.h / 2 - dy))
        Quartz.CATransaction.commit()
        ox, oy, ow, oh = d["box"]
        d["box"] = (ox + dx - d.get("dx", 0.0), oy + dy - d.get("dy", 0.0), ow, oh)
        d["dx"], d["dy"] = dx, dy

    def draw_clear(self, did: str = "") -> None:
        for key in ([did] if did else list(self.drawings)):
            d = self.drawings.pop(key, None)
            if d is not None:
                d["layer"].removeFromSuperlayer()

    # ------------------------------------------------------------ hotkey
    def on_flags(self, event: Any) -> None:
        if event.keyCode() != RIGHT_OPTION_KEYCODE:
            self._last_opt_down = 0.0  # another modifier in between: not a double tap
            return
        if not event.modifierFlags() & AppKit.NSEventModifierFlagOption:
            return  # key up
        now = time.monotonic()
        if now - self._last_opt_down <= DOUBLE_TAP_S:
            self._last_opt_down = 0.0
            emit({"t": "hotkey", "name": "toggle"})
        else:
            self._last_opt_down = now


def emit(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


class Inbox:
    """Messages on their way to the main thread. Every `strip`, `level` and `history` message
    says all there is to say, so only the newest of those waiting is drawn."""

    WHOLE = ("strip", "level", "history")

    def __init__(self, overlay: Overlay) -> None:
        self.overlay, self.waiting = overlay, deque()

    def put(self, msg: dict[str, Any]) -> None:
        self.waiting.append(msg)
        AppHelper.callAfter(self.drain)

    def drain(self) -> None:
        batch = []
        while self.waiting:
            batch.append(self.waiting.popleft())
        last = {m.get("t"): i for i, m in enumerate(batch)}
        for i, m in enumerate(batch):
            if m.get("t") in self.WHOLE and last[m["t"]] != i:
                continue
            try:
                self.overlay.handle(m)
            except (KeyError, TypeError, ValueError) as e:  # one bad message must not end the overlay
                print(f"overlay: {type(e).__name__}: {e}", file=sys.stderr)


def read_stdin(overlay: Overlay) -> None:
    inbox = Inbox(overlay)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        inbox.put(msg)
    AppHelper.callAfter(AppKit.NSApp.terminate_, None)  # the agent went away


def main() -> int:
    app = AppKit.NSApplication.sharedApplication()
    # macOS activates a newly started app, which would take the keyboard from the one in front.
    # One that may not be activated is left alone; it becomes an ordinary accessory afterwards.
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    AppHelper.callLater(0.2, app.setActivationPolicy_, AppKit.NSApplicationActivationPolicyAccessory)
    overlay = Overlay()
    AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
        AppKit.NSEventMaskFlagsChanged, overlay.on_flags)
    AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(AppKit.NSEventMaskKeyDown, overlay.on_key)
    threading.Thread(target=read_stdin, args=(overlay,), daemon=True).start()
    emit({"t": "ready", "width": overlay.w, "height": overlay.h})
    app.run()  # (AppHelper.runEventLoop would activate it)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
