import AppKit

if CommandLine.arguments.contains(Permission.screenQuestion) { exit(CGPreflightScreenCaptureAccess() ? 0 : 1) }

let app = NSApplication.shared
let delegate = MainActor.assumeIsolated { AppDelegate() }
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
