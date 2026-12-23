import AVFoundation
import AppKit
import ApplicationServices

/// The four macOS permissions TezDive needs, with how to check and ask for each.
enum Permission: CaseIterable {
    case microphone, accessibility, screenRecording, inputMonitoring

    var title: String {
        switch self {
        case .microphone: return "Microphone"
        case .accessibility: return "Accessibility"
        case .screenRecording: return "Screen Recording"
        case .inputMonitoring: return "Input Monitoring"
        }
    }

    var why: String {
        switch self {
        case .microphone: return "So I can hear you. Only while I’m listening."
        case .accessibility: return "So I can see the buttons in your apps, and click and type for you."
        case .screenRecording: return "So I can look when an app can’t be read. I look only while I’m working."
        case .inputMonitoring: return "So I notice your hand on the mouse, and stop. You can skip this one."
        }
    }

    /// The button that makes macOS ask.
    var askLabel: String {
        switch self {
        case .microphone: return "Let me hear you"
        case .accessibility: return "Let me click and type"
        case .screenRecording: return "Let me look"
        case .inputMonitoring: return "Let me notice you"
        }
    }

    /// The short line in Settings.
    func note(granted: Bool) -> String {
        switch self {
        case .microphone: return granted ? "Hears you while it’s listening" : "Off. I can’t hear you"
        case .accessibility: return granted ? "Finds buttons, clicks and types" : "Off. I can’t click or type"
        case .screenRecording: return granted ? "Looks when an app can’t be read" : "Off. I can’t look at the screen"
        case .inputMonitoring: return granted ? "Notices when you take over" : "Off. I may be slower to notice you take over"
        }
    }

    /// TezDive can run without this one (with less).
    var isOptional: Bool { self == .inputMonitoring }

    var isGranted: Bool {
        switch self {
        case .microphone: return AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        case .accessibility: return AXIsProcessTrusted()
        case .screenRecording: return CGPreflightScreenCaptureAccess()
        case .inputMonitoring: return CGPreflightListenEventAccess()
        }
    }

    /// macOS asks only once. After that the only way is the switch in System Settings.
    var wasRefused: Bool {
        if self == .microphone {
            return [.denied, .restricted].contains(AVCaptureDevice.authorizationStatus(for: .audio))
        }
        return !isGranted && UserDefaults.standard.bool(forKey: "asked.\(self)")
    }

    private var settingsPane: String {
        switch self {
        case .microphone: return "Privacy_Microphone"
        case .accessibility: return "Privacy_Accessibility"
        case .screenRecording: return "Privacy_ScreenCapture"
        case .inputMonitoring: return "Privacy_ListenEvent"
        }
    }

    func openSettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(settingsPane)") {
            NSWorkspace.shared.open(url)
        }
    }

    /// Show the system prompt where there is one; otherwise open the right page of System Settings.
    func request() {
        if self != .microphone { UserDefaults.standard.set(true, forKey: "asked.\(self)") }
        switch self {
        case .microphone:
            if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                AVCaptureDevice.requestAccess(for: .audio) { _ in }
            } else {
                openSettings()
            }
        case .accessibility:
            let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
            _ = AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
        case .screenRecording:
            if !CGRequestScreenCaptureAccess() { openSettings() }
        case .inputMonitoring:
            if !CGRequestListenEventAccess() { openSettings() }
        }
    }

    static var missingRequired: [Permission] { allCases.filter { !$0.isOptional && !$0.isGranted } }
}

func relaunch() {
    let path = Bundle.main.bundlePath
    let task = Process()
    task.executableURL = URL(fileURLWithPath: "/bin/sh")
    task.arguments = ["-c", "sleep 0.6; open \"$0\"", path]
    try? task.run()
    NSApp.terminate(nil)
}
