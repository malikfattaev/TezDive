import AVFoundation
import AppKit
import ApplicationServices

/// The macOS permissions TezDive needs, with how to check and ask for each.
enum Permission: String, CaseIterable, Identifiable {
    case microphone, accessibility, screenRecording
    var id: String { rawValue }

    var title: String {
        switch self {
        case .microphone: return "Микрофон"
        case .accessibility: return "Управление"
        case .screenRecording: return "Экран"
        }
    }

    var why: String {
        switch self {
        case .microphone: return "Слышать тебя"
        case .accessibility: return "Кликать и печатать в программах"
        case .screenRecording: return "Видеть, что открыто"
        }
    }

    var symbol: String {
        switch self {
        case .microphone: return "mic.fill"
        case .accessibility: return "cursorarrow.click.2"
        case .screenRecording: return "macwindow"
        }
    }

    var isGranted: Bool {
        switch self {
        case .microphone: return AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        case .accessibility: return AXIsProcessTrusted()
        case .screenRecording: return CGPreflightScreenCaptureAccess()
        }
    }

    private var askedKey: String { "asked.\(rawValue)" }

    /// Asked for already: macOS shows its question only once, so from now on it is the switch.
    var wasAsked: Bool { UserDefaults.standard.bool(forKey: askedKey) }

    private var settingsPane: String {
        switch self {
        case .microphone: return "Privacy_Microphone"
        case .accessibility: return "Privacy_Accessibility"
        case .screenRecording: return "Privacy_ScreenCapture"
        }
    }

    private func openSettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(settingsPane)") {
            NSWorkspace.shared.open(url)
        }
    }

    /// The system's own question the first time; later the right page of System Settings.
    func request() {
        let first = !wasAsked
        UserDefaults.standard.set(true, forKey: askedKey)
        guard first else { return openSettings() }
        switch self {
        case .microphone:
            if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                AVCaptureDevice.requestAccess(for: .audio) { _ in }
            } else {
                openSettings()
            }
        case .accessibility:
            let prompt = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
            _ = AXIsProcessTrustedWithOptions([prompt: true] as CFDictionary)
        case .screenRecording:
            if !CGRequestScreenCaptureAccess() { openSettings() }
        }
    }

    static var allGranted: Bool { allCases.allSatisfy(\.isGranted) }
}

func relaunch() {
    let task = Process()
    task.executableURL = URL(fileURLWithPath: "/bin/sh")
    task.arguments = ["-c", "while kill -0 \"$1\" 2>/dev/null; do sleep 0.1; done; open \"$0\"", Bundle.main.bundlePath,
                      "\(ProcessInfo.processInfo.processIdentifier)"]
    try? task.run()
    NSApp.terminate(nil)
}
