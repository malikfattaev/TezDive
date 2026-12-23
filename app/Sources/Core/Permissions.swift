import AVFoundation
import AppKit
import ApplicationServices

/// The macOS permissions TezDive needs, with how to check and ask for each.
enum Permission: String, CaseIterable, Identifiable {
    case microphone, accessibility, screenRecording
    var id: String { rawValue }

    var title: String {
        switch self {
        case .microphone: return "ГОЛОС"
        case .accessibility: return "КЛИКИ"
        case .screenRecording: return "ЭКРАН"
        }
    }

    var why: String {
        switch self {
        case .microphone: return "Слышать тебя"
        case .accessibility: return "Кликать и печатать в программах"
        case .screenRecording: return "Видеть, что открыто"
        }
    }

    /// The page of System Settings › Privacy & Security, as macOS calls it.
    var settingsName: String {
        switch self {
        case .microphone: return "«Микрофон»"
        case .accessibility: return "«Универсальный доступ»"
        case .screenRecording: return "«Запись экрана»"
        }
    }

    var symbol: String {
        switch self {
        case .microphone: return "mic"
        case .accessibility: return "cursorarrow.click.2"
        case .screenRecording: return "macwindow"
        }
    }

    var isGranted: Bool {
        switch self {
        case .microphone: return AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        case .accessibility: return AXIsProcessTrusted()
        case .screenRecording: return CGPreflightScreenCaptureAccess() || Permission.screenIsAllowed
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

    static var granted: Set<Permission> { Set(allCases.filter(\.isGranted)) }
    static var allGranted: Bool { allCases.allSatisfy(\.isGranted) }

    // MARK: the screen

    static let screenQuestion = "--can-see-the-screen"
    private static var screenIsAllowed = false
    private static var screenCheck: Process?

    /// macOS tells a running program about the screen only once, at its start, so a new copy of this
    /// one is asked. The core, which does the looking, is a new process too.
    static func lookAgainAtScreen() {
        guard screenRecording.wasAsked, !screenRecording.isGranted, screenCheck == nil else { return }
        let check = Process()
        check.executableURL = Bundle.main.executableURL
        check.arguments = [screenQuestion]
        check.terminationHandler = { p in
            DispatchQueue.main.async {
                screenIsAllowed = p.terminationStatus == 0
                screenCheck = nil
            }
        }
        if (try? check.run()) != nil { screenCheck = check }
    }
}

@MainActor func relaunch() {
    let task = Process()
    task.executableURL = URL(fileURLWithPath: "/bin/sh")
    task.arguments = ["-c", "while kill -0 \"$1\" 2>/dev/null; do sleep 0.1; done; open \"$0\"", Bundle.main.bundlePath,
                      "\(ProcessInfo.processInfo.processIdentifier)"]
    try? task.run()
    NSApp.terminate(nil)
}
