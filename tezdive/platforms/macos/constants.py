"""Numeric macOS constants used by the backend, written out so the pure logic (and its tests)
does not need PyObjC.

UNTESTED ON macOS HERE: values come from Apple's public headers (CGEventTypes.h, Events.h,
AXError.h, AXValue.h). `tests/platforms/macos/test_live.py::test_constants_match_quartz` checks
them against the real Quartz module on a Mac.
"""

from __future__ import annotations

# Our marker, stored in kCGEventSourceUserData on every event we post: 'TAND'.
TEZDIVE_EVENT_MARKER = 0x54414E44

# ---------------------------------------------------------------- CGEventType
kCGEventLeftMouseDown = 1
kCGEventLeftMouseUp = 2
kCGEventRightMouseDown = 3
kCGEventRightMouseUp = 4
kCGEventMouseMoved = 5
kCGEventLeftMouseDragged = 6
kCGEventRightMouseDragged = 7
kCGEventKeyDown = 10
kCGEventKeyUp = 11
kCGEventFlagsChanged = 12
kCGEventScrollWheel = 22
kCGEventOtherMouseDown = 25
kCGEventOtherMouseUp = 26
kCGEventOtherMouseDragged = 27
kCGEventTapDisabledByTimeout = 0xFFFFFFFE
kCGEventTapDisabledByUserInput = 0xFFFFFFFF

MOUSE_EVENT_TYPES = frozenset({
    kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventRightMouseDown, kCGEventRightMouseUp,
    kCGEventMouseMoved, kCGEventLeftMouseDragged, kCGEventRightMouseDragged, kCGEventScrollWheel,
    kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGEventOtherMouseDragged,
})
KEY_EVENT_TYPES = frozenset({kCGEventKeyDown})

# ---------------------------------------------------------------- CGEventField
kCGMouseEventClickState = 1
kCGKeyboardEventKeycode = 9
kCGEventSourceUserData = 42

# ---------------------------------------------------------------- misc CGEvent enums
kCGMouseButtonLeft = 0
kCGMouseButtonRight = 1
kCGHIDEventTap = 0
kCGSessionEventTap = 1
kCGHeadInsertEventTap = 0
kCGEventTapOptionListenOnly = 1
kCGScrollEventUnitPixel = 0
kCGScrollEventUnitLine = 1
kCGEventSourceStatePrivate = -1
kCGEventSourceStateCombinedSessionState = 0
kCGEventSourceStateHIDSystemState = 1

# ---------------------------------------------------------------- CGEventFlags
kCGEventFlagMaskShift = 0x00020000
kCGEventFlagMaskControl = 0x00040000
kCGEventFlagMaskAlternate = 0x00080000
kCGEventFlagMaskCommand = 0x00100000
kCGEventFlagMaskNumericPad = 0x00200000
kCGEventFlagMaskSecondaryFn = 0x00800000

# ---------------------------------------------------------------- AXError
kAXErrorSuccess = 0
kAXErrorFailure = -25200
kAXErrorIllegalArgument = -25201
kAXErrorInvalidUIElement = -25202
kAXErrorCannotComplete = -25204
kAXErrorAttributeUnsupported = -25205
kAXErrorActionUnsupported = -25206
kAXErrorAPIDisabled = -25211
kAXErrorNoValue = -25212

# ---------------------------------------------------------------- AXValueType
kAXValueCGPointType = 1
kAXValueCGSizeType = 2
kAXValueCGRectType = 3
kAXValueCFRangeType = 4
kAXValueAXErrorType = 5

# ---------------------------------------------------------------- CGImage
kCGImageAlphaNone = 0
kCGImageAlphaPremultipliedLast = 1
kCGImageAlphaNoneSkipLast = 5
kCGInterpolationHigh = 3
