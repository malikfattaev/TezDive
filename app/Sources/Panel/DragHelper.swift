import AppKit
import SwiftUI

/// The app's icon, laid over System Settings to be dragged into the list of a permission: macOS
/// does not put a program there by itself. Stays with that window; goes when the permission is there.
@MainActor final class DragHelper {
    private static let size = CGSize(width: 330, height: 76)
    private static let sidebar: CGFloat = 260  // of System Settings, left of the list
    private var panel: NSPanel?
    private var timer: Timer?
    private var permission: Permission?
    private var ticks = 0

    func show(for permission: Permission) {
        self.permission = permission
        ticks = 0
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.follow() }
        }
    }

    func hide() {
        timer?.invalidate()
        timer = nil
        permission = nil
        panel?.close()
        panel = nil
    }

    private func follow() {
        guard let permission else { return }
        ticks += 1
        if permission == .screenRecording, ticks % 5 == 0 { Permission.lookAgainAtScreen() }
        if permission.isGranted { return hide() }
        guard let window = Self.settingsWindow() else {
            panel?.orderOut(nil)
            if panel != nil || ticks > 100 { hide() }  // closed, or never opened (20 s)
            return
        }
        let list = CGRect(x: window.minX + Self.sidebar, y: window.minY, width: window.width - Self.sidebar, height: window.height)
        let origin = NSPoint(x: (list.midX - Self.size.width / 2).rounded(), y: list.minY + 24)
        let panel = panel ?? make()
        if panel.frame.origin != origin { panel.setFrameOrigin(origin) }
        if !panel.isVisible { panel.orderFrontRegardless() }
    }

    private func make() -> NSPanel {
        let new = NSPanel(contentRect: NSRect(origin: .zero, size: Self.size), styleMask: [.borderless, .nonactivatingPanel],
                          backing: .buffered, defer: true)
        new.isOpaque = false
        new.backgroundColor = .clear
        new.hasShadow = false
        new.level = .floating
        new.isReleasedWhenClosed = false
        new.appearance = NSAppearance(named: .darkAqua)
        new.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        let view = NSHostingView(rootView: DragHelperView())
        view.frame = NSRect(origin: .zero, size: Self.size)
        let handle = AppDragView(frame: view.bounds)
        handle.autoresizingMask = [.width, .height]
        view.addSubview(handle)
        new.contentView = view
        panel = new
        return new
    }

    /// Where System Settings is, from the bottom left as AppKit counts. Needs no permission.
    private static func settingsWindow() -> CGRect? {
        guard let settings = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.systempreferences").first,
              let all = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]],
              let screen = NSScreen.screens.first else { return nil }
        for window in all where window[kCGWindowOwnerPID as String] as? pid_t == settings.processIdentifier
            && window[kCGWindowLayer as String] as? Int == 0 {
            if let bounds = window[kCGWindowBounds as String] as? NSDictionary, let box = CGRect(dictionaryRepresentation: bounds),
               box.height > 300, box.width > 500 {
                return CGRect(x: box.minX, y: screen.frame.height - box.maxY, width: box.width, height: box.height)
            }
        }
        return nil
    }
}

private struct DragHelperView: View {
    var body: some View {
        HStack(spacing: 12) {
            Image(nsImage: NSWorkspace.shared.icon(forFile: Bundle.main.bundlePath)).resizable().frame(width: 48, height: 48)
            VStack(alignment: .leading, spacing: 2) {
                Text("Drag me into the list").font(.system(size: 13, weight: .semibold))
                Text("or turn me on if I'm already there").font(.system(size: 11)).foregroundStyle(.white.opacity(0.6))
            }
            Spacer(minLength: 0)
            Image(systemName: "arrow.up").font(.system(size: 15, weight: .semibold)).foregroundStyle(Style.blue)
        }
        .foregroundStyle(.white)
        .padding(.horizontal, 14)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .glass(radius: 24)
        .environment(\.colorScheme, .dark)
    }
}

/// Drags this app as a file, as from the Applications folder.
private final class AppDragView: NSView, NSDraggingSource {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func resetCursorRects() { addCursorRect(bounds, cursor: .openHand) }
    override func mouseDown(with event: NSEvent) {}  // the drag begins when the mouse moves

    override func mouseDragged(with event: NSEvent) {
        let item = NSDraggingItem(pasteboardWriter: Bundle.main.bundleURL as NSURL)
        let at = convert(event.locationInWindow, from: nil)
        item.setDraggingFrame(NSRect(x: at.x - 24, y: at.y - 24, width: 48, height: 48),
                              contents: NSWorkspace.shared.icon(forFile: Bundle.main.bundlePath))
        beginDraggingSession(with: [item], event: event, source: self)
    }

    func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
        [.copy, .link, .generic]
    }

    func ignoreModifierKeys(for session: NSDraggingSession) -> Bool { true }
}
