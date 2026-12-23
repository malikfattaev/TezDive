"""Apple accessibility roles -> TezDive's normalised roles (core/types.UIElement.role).

Pure Python. Mapping notes (also in docs/notes/macos.md):
- AXSecureTextField (subrole of AXTextField) -> "securetextfield" (an addition to the contract's
  role list; its value is never read).
- AXRadioButton -> "radio" (value 1 = selected), except subrole
  AXTabButton -> "tab".
- AXPopUpButton, AXMenuButton, AXDisclosureTriangle -> "button".
- AXComboBox, AXTextArea, AXSearchField subrole -> "textfield".
- AXTable, AXOutline, AXBrowser, AXGrid, AXList -> "list"; AXRow / AXOutlineRow -> "row".
- AXStaticText, AXHeading -> "text".
- AXWindow, AXSheet, AXDrawer, AXSystemDialog -> "window".
- Containers (AXGroup, AXScrollArea, AXSplitGroup, AXToolbar, AXTabGroup, AXWebArea, ...) -> "group".
- Everything else (AXImage, AXSlider, AXCell, AXProgressIndicator, ...) -> "other".
- A group/other/image element that offers AXPress (clickable div in a web page) -> "button".
"""

from __future__ import annotations

_ROLE_MAP: dict[str, str] = {
    "AXButton": "button",
    "AXPopUpButton": "button",
    "AXMenuButton": "button",
    "AXDisclosureTriangle": "button",
    "AXTextField": "textfield",
    "AXTextArea": "textfield",
    "AXComboBox": "textfield",
    "AXSecureTextField": "securetextfield",
    "AXLink": "link",
    "AXMenuItem": "menuitem",
    "AXMenuBarItem": "menuitem",
    "AXCheckBox": "checkbox",
    "AXRadioButton": "radio",
    "AXTab": "tab",
    "AXList": "list",
    "AXTable": "list",
    "AXOutline": "list",
    "AXBrowser": "list",
    "AXGrid": "list",
    "AXRow": "row",
    "AXStaticText": "text",
    "AXHeading": "text",
    "AXWindow": "window",
    "AXSheet": "window",
    "AXDrawer": "window",
    "AXGroup": "group",
    "AXSplitGroup": "group",
    "AXScrollArea": "group",
    "AXLayoutArea": "group",
    "AXLayoutItem": "group",
    "AXToolbar": "group",
    "AXTabGroup": "group",
    "AXRadioGroup": "group",
    "AXWebArea": "group",
    "AXMenu": "group",
    "AXMenuBar": "group",
    "AXApplication": "group",
    "AXColumn": "group",
    "AXSplitter": "other",
    "AXScrollBar": "other",
    "AXImage": "other",
    "AXCell": "other",
    "AXSlider": "other",
}

_SUBROLE_MAP: dict[str, str] = {
    "AXSecureTextField": "securetextfield",
    "AXSearchField": "textfield",
    "AXTabButton": "tab",
    "AXOutlineRow": "row",
    "AXTableRow": "row",
    "AXSwitch": "checkbox",
    "AXToggle": "checkbox",
    "AXDialog": "window",
    "AXSystemDialog": "window",
    "AXFloatingWindow": "window",
}

# Roles the planner acts on directly.
INTERACTIVE_ROLES = frozenset(
    {"button", "textfield", "securetextfield", "link", "menuitem", "checkbox", "radio", "tab", "row"}
)
# Roles whose plain-text descendants are folded into the element's own name
# (a web button containing a <span>Save</span> becomes one element named "Save").
FOLDING_ROLES = frozenset({"button", "link", "menuitem", "checkbox", "radio", "tab"})
# Roles that are pure layout when they have no name/value/actions: skipped, children kept.
LAYOUT_ROLES = frozenset({"group", "other"})
TEXT_INPUT_ROLES = frozenset({"textfield", "securetextfield"})

# AX roles whose action names we fetch (one extra IPC each, so not for everything).
_ACTION_AX_ROLES = frozenset({
    "AXButton", "AXPopUpButton", "AXMenuButton", "AXDisclosureTriangle", "AXCheckBox",
    "AXRadioButton", "AXMenuItem", "AXMenuBarItem", "AXLink", "AXTextField", "AXTextArea",
    "AXComboBox", "AXRow", "AXSlider", "AXIncrementor", "AXTab", "AXCell",
})
# Inside a web area, clickable divs are AXGroup/AXImage with AXPress: fetch their actions too.
_WEB_ACTION_AX_ROLES = frozenset({"AXGroup", "AXImage", "AXStaticText"})

# AX action names -> normalised names (UIElement.actions).
ACTION_MAP: dict[str, str] = {
    "AXPress": "press",
    "AXShowMenu": "menu",
    "AXIncrement": "increment",
    "AXDecrement": "decrement",
    "AXConfirm": "confirm",
    "AXCancel": "cancel",
    "AXRaise": "raise",
    "AXPick": "pick",
    "AXOpen": "open",
    "AXScrollToVisible": "scroll_to_visible",
}


def normalize_role(ax_role: str, ax_subrole: str = "", ax_actions: list[str] | None = None) -> str:
    """Map an AX role/subrole (and, for clickable groups, its actions) to a normalised role."""
    role = _SUBROLE_MAP.get(ax_subrole or "") or _ROLE_MAP.get(ax_role or "", "other")
    if role in ("group", "other") and ax_actions and "AXPress" in ax_actions and ax_role in (
        "AXGroup", "AXImage", "AXUnknown", ""
    ):
        return "button"
    return role


def should_fetch_actions(ax_role: str, in_web_area: bool) -> bool:
    return ax_role in _ACTION_AX_ROLES or (in_web_area and ax_role in _WEB_ACTION_AX_ROLES)


def normalize_actions(ax_actions: list[str] | None, role: str) -> list[str]:
    """Normalised action names, plus "focus" for text inputs (AXFocused is settable on them)."""
    out: list[str] = []
    for a in ax_actions or []:
        n = ACTION_MAP.get(a)
        if n and n not in out:
            out.append(n)
    if role in TEXT_INPUT_ROLES and "focus" not in out:
        out.append("focus")
    return out
