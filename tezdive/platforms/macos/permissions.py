"""Permission messages (pure) and checks (macOS, lazy PyObjC).

UNTESTED ON macOS HERE: `check_permissions` calls AXIsProcessTrustedWithOptions,
CGPreflightScreenCaptureAccess / CGRequestScreenCaptureAccess and CGPreflightListenEventAccess.
"""

from __future__ import annotations

import os

ACCESSIBILITY = "Accessibility"
SCREEN_RECORDING = "Screen Recording"
INPUT_MONITORING = "Input Monitoring"

_WHERE = {
    ACCESSIBILITY: "System Settings > Privacy & Security > Accessibility",
    SCREEN_RECORDING: "System Settings > Privacy & Security > Screen & System Audio Recording",
    INPUT_MONITORING: "System Settings > Privacy & Security > Input Monitoring",
}
_WHY = {
    ACCESSIBILITY: "to read the accessibility tree and send clicks and keys",
    SCREEN_RECORDING: "to capture screen frames",
    INPUT_MONITORING: "to notice your own mouse and keyboard so the agent pauses for you",
}


def host_app_hint(env: dict[str, str] | None = None) -> str:
    """The app macOS attributes the permission to (the terminal or IDE running Python)."""
    env = dict(os.environ) if env is None else env
    term = env.get("TERM_PROGRAM", "")
    names = {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code",
             "WezTerm": "WezTerm", "ghostty": "Ghostty", "WarpTerminal": "Warp"}
    return names.get(term, term or "the app that runs TezDive (your terminal or IDE)")


def permission_error_message(missing: list[str], host: str | None = None) -> str:
    host = host or host_app_hint()
    lines = [f"TezDive is missing macOS permission{'s' if len(missing) > 1 else ''}: "
             + ", ".join(missing) + "."]
    for m in missing:
        lines.append(f"- {m} ({_WHY.get(m, '')}): open {_WHERE.get(m, 'System Settings')}, "
                     f"enable {host}, then restart it.")
    return "\n".join(lines)


def check_permissions(*, prompt: bool = True, need_screen: bool = True,
                      need_input_monitoring: bool = False) -> list[str]:
    """Return the names of missing permissions (prompting the user for them once)."""
    missing: list[str] = []
    from ApplicationServices import AXIsProcessTrustedWithOptions

    if not AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": bool(prompt)}):
        missing.append(ACCESSIBILITY)
    import Quartz

    if need_screen:
        preflight = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
        request = getattr(Quartz, "CGRequestScreenCaptureAccess", None)
        if (preflight is not None and not preflight()
                and not (prompt and request is not None and request())):
            missing.append(SCREEN_RECORDING)
    preflight_listen = getattr(Quartz, "CGPreflightListenEventAccess", None)
    request_listen = getattr(Quartz, "CGRequestListenEventAccess", None)
    if preflight_listen is not None and not preflight_listen():
        granted = bool(prompt and request_listen is not None and request_listen())
        if not granted and need_input_monitoring:
            missing.append(INPUT_MONITORING)
    return missing
