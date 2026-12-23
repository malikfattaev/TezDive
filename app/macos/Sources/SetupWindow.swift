import AppKit
import Carbon.HIToolbox
import SwiftUI

/// A titled window whose content runs up under a see-through title bar.
func plainWindow<V: View>(_ title: String, _ size: CGSize, _ view: V) -> NSWindow {
    let window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                          styleMask: [.titled, .closable, .miniaturizable, .fullSizeContentView], backing: .buffered, defer: false)
    window.title = title
    window.titleVisibility = .hidden
    window.titlebarAppearsTransparent = true
    window.isMovableByWindowBackground = true
    window.isReleasedWhenClosed = false
    let host = NSHostingView(rootView: view)
    host.sizingOptions = []
    host.frame = NSRect(origin: .zero, size: size)
    window.contentView = host
    window.setContentSize(size)
    window.center()
    return window
}

/// Listens for key presses in our own window only (no permission needed, nothing global).
final class KeyPresses {
    private var monitor: Any?
    private var lastTap = 0.0

    /// `taken` says whether the press was used; two quick taps of right Option count as one press.
    func start(_ taken: @escaping (Shortcut) -> Bool, escape: @escaping () -> Bool = { false }) {
        stop()
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .flagsChanged]) { [weak self] event in
            if event.type == .flagsChanged {
                guard event.keyCode == kVK_RightOption, event.modifierFlags.contains(.option) else { return event }
                if event.timestamp - (self?.lastTap ?? 0) < 0.4 { _ = taken(.rightOptionTwice) }
                self?.lastTap = event.timestamp
                return event
            }
            if event.keyCode == kVK_Escape { return escape() ? nil : event }
            let held = event.modifierFlags.intersection([.control, .option, .command])
            guard !held.isEmpty, let pressed = Shortcut(event) else { return event }
            return taken(pressed) ? nil : event
        }
    }

    func stop() {
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
    }
}

/// Shows the first-run window, watches the permissions while it is open, and remembers the step.
final class SetupWindow: NSObject, NSWindowDelegate {
    private var window: NSWindow?
    private(set) var model: SetupModel?
    private var timer: Timer?
    private let keys = KeyPresses()
    private var moved = false
    var prepare: (SetupModel) -> Void = { _ in }
    var onClosed: () -> Void = {}

    var isOpen: Bool { window?.isVisible ?? false }

    func show(at step: SetupStep? = nil) {
        if window == nil {
            let model = SetupModel(.live)
            self.model = model
            prepare(model)
            let finished = model.onFinished
            model.onFinished = { [weak self] in
                finished()
                self?.rideOff()
            }
            let window = plainWindow("Set up TezDive", SetupView.size, SetupView(model: model))
            window.delegate = self
            self.window = window
            moved = false
            if model.step == .tryIt { model.go(.tryIt) }  // it starts the core again
        }
        if let step { model?.go(step) }
        NSApp.setActivationPolicy(.regular)  // in the Dock while it's open, so it can be found again
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.tick() }
        keys.start { [weak self] pressed in
            guard let model = self?.model, model.step == .shortcut, self?.window?.isKeyWindow == true else { return false }
            if pressed.modifiers == UInt32(cmdKey), ["Q", "W", "H", "M"].contains(pressed.key) { return false }
            if pressed == model.shortcut, model.shortcutProblem == nil { model.shortcutPressed() } else { model.use(pressed) }
            return true
        }
    }

    private func tick() {
        guard let model, let window else { return }
        if model.step == .permissions { model.look() }
        if model.step == .tryIt, !moved, let screen = window.screen ?? NSScreen.main {
            moved = true  // aside, so the strip and Notes are in view
            var frame = window.frame
            frame.origin.x = screen.visibleFrame.minX + 24
            window.setFrame(frame, display: true, animate: !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion)
        }
    }

    private func rideOff() {
        let ride = model?.step == .end && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        model?.leaving = ride
        DispatchQueue.main.asyncAfter(deadline: .now() + (ride ? 0.3 : 0)) { [weak self] in self?.window?.close() }
    }

    func windowWillClose(_ notification: Notification) {
        timer?.invalidate()
        keys.stop()
        if model?.step == .end, model?.leaving == false { UserDefaults.standard.set(true, forKey: "setupDone") }
        window = nil
        model = nil
        NSApp.setActivationPolicy(.accessory)
        onClosed()
    }
}

/// Settings, with "What TezDive remembers" as one of its pages.
final class SettingsWindow: NSObject, NSWindowDelegate {
    private var window: NSWindow?
    private let keys = KeyPresses()
    let model = SettingsModel(.live)

    func show(_ pane: SettingsPane? = nil) {
        model.refresh()
        if let pane { model.pane = pane }
        if window == nil {
            window = plainWindow("TezDive Settings", SettingsView.size, SettingsView(model: model))
            window?.delegate = self
        }
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        keys.start({ [weak self] pressed in
            guard let model = self?.model, model.recording, self?.window?.isKeyWindow == true else { return false }
            model.record(pressed)
            return true
        }, escape: { [weak self] in
            guard let model = self?.model, model.recording else { return false }
            model.toggleRecording()
            return true
        })
    }

    func windowWillClose(_ notification: Notification) {
        keys.stop()
        if model.recording { model.toggleRecording() }
    }
}
