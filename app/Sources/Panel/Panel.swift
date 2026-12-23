import AppKit
import SwiftUI

/// The panel under the menu-bar icon. It does not take the focus from the program in front: that
/// is the one TezDive works in.
@MainActor final class Panel: NSPanel {
    private let model: PanelModel
    private weak var button: NSStatusBarButton?
    private var outside: Any?
    private var shown: CGFloat = 0  // how much of the window the panel takes, from the top
    private var isOpen = false  // it stays visible for a moment after this turns off
    private var turns = 0       // how many times it began to open or close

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
        let host = NSHostingView(rootView: PanelView(model: model) { [weak self] height in self?.shown = height })
        host.sizingOptions = []
        contentView = host
        model.onLook = { [weak self] in self?.place() }  // the icon moves when others come and go
    }

    override var canBecomeKey: Bool { true }

    func toggle() { if isOpen { close() } else { show() } }

    func show() {
        guard !isOpen else { return }
        isOpen = true
        ignoresMouseEvents = false
        if !isVisible {
            alphaValue = 0
            contentView?.layoutSubtreeIfNeeded()
            place()
        }
        model.watch(true)
        makeKeyAndOrderFront(nil)
        // once the small one has been drawn: there must be something to grow from
        DispatchQueue.main.async { [weak self] in self?.animate() }
        // after the button's own mouse-up, which would put its highlight out
        DispatchQueue.main.async { [weak self] in self?.button?.highlight(true) }
        outside = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            // while something is still to be allowed the user goes to System Settings and back
            MainActor.assumeIsolated { if let self, self.model.isReady { self.close() } }
        }
    }

    override func close() {
        guard isOpen else { return }
        isOpen = false
        ignoresMouseEvents = true  // a click where it is fading is for what lies below
        if let outside { NSEvent.removeMonitor(outside) }
        outside = nil
        model.watch(false)
        button?.highlight(false)
        animate()
    }

    /// Grow and fade in, or back; it can turn round half way.
    private func animate() {
        model.isOpen = isOpen
        turns += 1
        let turn = turns
        NSAnimationContext.runAnimationGroup { context in
            context.duration = Style.fade
            animator().alphaValue = isOpen ? 1 : 0
        } completionHandler: { [weak self] in
            MainActor.assumeIsolated {
                guard let self, !self.isOpen, turn == self.turns else { return }
                self.orderOut(nil)
                self.model.showsSettings = false
            }
        }
    }

    /// The empty part of the window below the panel is outside it, too.
    override func sendEvent(_ event: NSEvent) {
        if event.type == .leftMouseDown || event.type == .rightMouseDown,
           event.locationInWindow.y < frame.height - shown + Style.room.bottom {
            if model.isReady { close() }
            return
        }
        super.sendEvent(event)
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

    /// Centred under the icon, a little below the menu bar, never past the edge of the screen. The window
    /// is always of one size: when it grew along with the panel, the panel jumped (23 Dec).
    private func place() {
        guard let button, let icon = button.window, let screen = icon.screen ?? NSScreen.main else { return }
        let edges = screen.visibleFrame.insetBy(dx: Style.gap, dy: Style.gap)
        let x = min(max(icon.frame.midX - Style.width / 2, edges.minX), edges.maxX - Style.width) - Style.room.leading
        let top = (Panel.isPlaced(button) ? icon.frame.minY : screen.visibleFrame.maxY) - Style.gap + Style.room.top
        let size = CGSize(width: Style.width + Style.room.leading + Style.room.trailing, height: Style.height)
        let place = NSRect(x: x.rounded(), y: (top - size.height).rounded(), width: size.width, height: size.height)
        model.icon = UnitPoint(x: (icon.frame.midX - place.minX) / place.width, y: 0)
        if place != frame { setFrame(place, display: true) }
    }
}
