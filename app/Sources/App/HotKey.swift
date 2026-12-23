import AppKit
import Carbon.HIToolbox

/// The system-wide shortcut ⌃⌥Space. Uses the Carbon hot-key API, which needs no permission and
/// keeps the key press away from the app in front.
final class HotKey {
    static let shown = "⌃⌥Пробел"
    private var ref: EventHotKeyRef?
    private var handler: EventHandlerRef?
    private static var action: (() -> Void)?

    init?(action: @escaping () -> Void) {
        HotKey.action = action
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let callback: EventHandlerUPP = { _, _, _ in
            HotKey.action?()
            return noErr
        }
        guard InstallEventHandler(GetApplicationEventTarget(), callback, 1, &spec, nil, &handler) == noErr else { return nil }
        let id = EventHotKeyID(signature: OSType(0x545A_4456), id: 1)  // 'TZDV'
        guard RegisterEventHotKey(UInt32(kVK_Space), UInt32(controlKey | optionKey), id, GetApplicationEventTarget(), 0, &ref) == noErr
        else { return nil }  // another app already owns this shortcut
    }

    deinit {
        if let ref { UnregisterEventHotKey(ref) }
        if let handler { RemoveEventHandler(handler) }
    }
}
