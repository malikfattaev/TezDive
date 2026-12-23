import AppKit
import SwiftUI

/// The panel under the menu-bar icon. It does not take the focus from the program in front: that
/// is the one TezDive works in.
@MainActor final class Panel: NSPanel {
    private let model: PanelModel
    private weak var button: NSStatusBarButton?
    private var outside: Any?

    init(model: PanelModel, under button: NSStatusBarButton) {
        self.model = model
        self.button = button
        super.init(contentRect: NSRect(x: 0, y: 0, width: Style.width, height: 100),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false  // the glass has its own, round like itself
        level = .popUpMenu
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        appearance = NSAppearance(named: .darkAqua)
        isReleasedWhenClosed = false
        let host = NSHostingView(rootView: PanelView(model: model) { [weak self] size in self?.place(size) })
        host.sizingOptions = []
        contentView = host
        model.onLook = { [weak self] in self.map { $0.place($0.frame.size) } }  // the icon moves when others come and go
    }

    override var canBecomeKey: Bool { true }

    func toggle() { if isVisible { close() } else { show() } }

    func show() {
        guard !isVisible else { return }
        contentView?.layoutSubtreeIfNeeded()
        place(contentView?.fittingSize ?? frame.size)
        model.watch(true)
        makeKeyAndOrderFront(nil)
        // after the button's own mouse-up, which would put its highlight out
        DispatchQueue.main.async { [weak self] in self?.button?.highlight(true) }
        outside = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            // while something is still to be allowed the user goes to System Settings and back
            MainActor.assumeIsolated { if let self, self.model.isReady { self.close() } }
        }
    }

    override func close() {
        if let outside { NSEvent.removeMonitor(outside) }
        outside = nil
        model.watch(false)
        model.showsSettings = false
        button?.highlight(false)
        super.close()
    }

    override func cancelOperation(_ sender: Any?) { close() }

    /// ⌘V and the like: the menu that knows them belongs to a program that is not in front.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        super.performKeyEquivalent(with: event) || NSApp.mainMenu?.performKeyEquivalent(with: event) == true
    }

    /// The icon gets its place in the menu bar a moment after the start.
    static func isPlaced(_ button: NSStatusBarButton) -> Bool {
        guard let icon = button.window, let screen = icon.screen else { return false }
        return icon.frame.height > 0 && icon.frame.maxY >= screen.frame.maxY - 1
    }

    /// Centred under the icon, a little below the menu bar, never past the edge of the screen.
    private func place(_ size: CGSize) {
        guard size.height > 0, let button, let icon = button.window, let screen = icon.screen ?? NSScreen.main else { return }
        let edges = screen.visibleFrame.insetBy(dx: Style.gap, dy: Style.gap)
        let x = min(max(icon.frame.midX - Style.width / 2, edges.minX), edges.maxX - Style.width) - Style.room.leading
        let top = (Panel.isPlaced(button) ? icon.frame.minY : screen.visibleFrame.maxY) - Style.gap + Style.room.top
        let place = NSRect(x: x.rounded(), y: (top - size.height).rounded(), width: size.width, height: size.height)
        if place != frame { setFrame(place, display: true) }
    }
}
