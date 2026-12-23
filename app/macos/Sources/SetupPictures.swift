import AppKit
import SwiftUI

/// `TezDive --pictures <folder>`: draws every screen and state of setup, Settings and the menu-bar
/// icon to PNGs, light and dark, off screen. Pretend services: no Keychain, network, core or prompts.
enum Pictures {
    static func run(_ folder: String) -> Never {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        let dir = URL(fileURLWithPath: folder)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let suite = "dev.tezdive.pictures"
        let defaults = UserDefaults(suiteName: suite)!

        // two pretend plugins (a key one and an experimental OAuth one) and one that can't be used
        let pretendPlugins = PluginCatalog.parse(Data(#"""
            {"dir": "/Users/you/Library/Application Support/TezDive/providers", "providers": [
             {"id": "acme", "valid": true, "title": "Acme AI", "subtitle": "Fast models with one key", "experimental": false,
              "auth": {"kind": "key", "key_label": "Acme API key", "key_url": "https://acme.example/keys"}, "token_env": "TEZDIVE_PROVIDER_TOKEN_ACME"},
             {"id": "nimbus", "valid": true, "title": "Nimbus", "subtitle": "Sign in with your Nimbus account", "experimental": true,
              "auth": {"kind": "oauth", "authorize_url": "https://nimbus.example/authorize", "token_url": "https://nimbus.example/token",
                       "client_id": "tezdive", "redirect_port": 53682}, "token_env": "TEZDIVE_PROVIDER_TOKEN_NIMBUS"},
             {"id": "half-done", "valid": false, "error": "provider plugin \"half-done\": planner.base_url: missing; auth.redirect_port: must be a whole number from 1024 to 65535 (the app listens on http://<redirect_host>:<port><redirect_path>)"}
            ]}
            """#.utf8))!

        func services(keys: Set<Provider> = [], granted: Set<Permission> = [], refused: Set<Permission> = [],
                      chatGPT: Bool = false, signs: Bool = false, plugins: Bool = false, pluginKeys: Set<String> = [],
                      pluginSignedIn: Set<String> = [], claude: String? = nil) -> Services {
            defaults.removePersistentDomain(forName: suite)
            var signedIn = ChatGPTService.off
            signedIn.isSignedIn = { true }
            signedIn.email = { "you@example.com" }
            if signs {  // the browser comes back at once and the plan is usable
                signedIn.signIn = { done in done(nil) }
                signedIn.check = { $0(KeyCheck(ok: true, model: "gpt-6.1-terra")) }
            }
            var s = Services(key: { keys.contains($0) ? "pretend-4f2c" : nil }, saveKey: { _, _ in true }, deleteKey: { _ in },
                             checkKey: { _, _, _ in }, granted: granted.contains, refused: refused.contains, ask: { _ in },
                             openPermissionPage: { _ in }, open: { _ in }, microphone: { "MacBook Pro Microphone" },
                             appleSpeech: true, defaults: defaults, chatGPT: chatGPT ? signedIn : .off)
            if plugins {
                var p = PluginServices.none
                p.catalog = { pretendPlugins }
                p.reload = { $0(pretendPlugins) }
                p.key = { pluginKeys.contains($0) ? "pretend-9a1e" : nil }
                p.isSignedIn = { pluginSignedIn.contains($0) }
                s.plugins = p
            }
            s.claudeCode = ClaudeCodeService(path: { claude }, locate: { $0(claude) }, check: { _, _ in })
            return s
        }

        func shoot<V: View>(_ name: String, _ size: CGSize, _ view: V) {
            for dark in [false, true] {
                autoreleasepool {
                    // drawn as the front window would be, so the main buttons show the accent colour
                    let window = plainWindow(name, size, view.environment(\.controlActiveState, .key))
                    window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
                    RunLoop.main.run(until: Date().addingTimeInterval(0.15))
                    let frame = window.contentView!.superview!  // with the title bar's buttons
                    frame.layoutSubtreeIfNeeded()
                    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
                                               bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
                    rep.size = size
                    frame.cacheDisplay(in: frame.bounds, to: rep)
                    try? rep.representation(using: .png, properties: [:])?
                        .write(to: dir.appendingPathComponent("\(name)-\(dark ? "dark" : "light").png"))
                }
            }
            print(name)
        }

        func setup(_ name: String, _ step: SetupStep, _ s: Services, tall: Bool = false, _ change: (SetupModel) -> Void = { _ in }) {
            let model = SetupModel(s)
            model.go(step)
            change(model)
            // tall: the whole list, for looking at rows below the fold
            let size = tall ? CGSize(width: SetupView.size.width, height: 1060) : SetupView.size
            shoot(name, size, SetupView(model: model, size: size))
        }

        // setup, in order
        let three: Set<Permission> = [.microphone, .accessibility, .screenRecording]
        setup("setup-1-hello", .hello, services())
        setup("setup-2-ai", .ai, services())
        setup("setup-2-ai-chatgpt-waiting", .ai, services()) { $0.chatGPT = .waiting }
        setup("setup-2-ai-chatgpt-checking", .ai, services()) { $0.chatGPT = .checking }
        setup("setup-2-ai-chatgpt-welcome", .ai, services(chatGPT: true, signs: true)) { $0.signInToChatGPT() }
        setup("setup-2-ai-chatgpt-signed-in", .ai, services(chatGPT: true)) { $0.chooseChatGPT() }
        setup("setup-2-ai-chatgpt-not-allowed", .ai, services()) { $0.chatGPT = .failed(ChatGPTAuth.notAllowed) }
        setup("setup-2-ai-claude", .ai, services()) { $0.choose(.anthropic) }
        setup("setup-2-ai-openrouter", .ai, services()) { $0.choose(.openrouter) }
        setup("setup-2-ai-checking", .ai, services()) { $0.choose(.anthropic); $0.entries[.anthropic]!.pretend(.checking, text: "sk-ant-api03-pretend") }
        setup("setup-2-ai-works", .ai, services()) { $0.choose(.anthropic); $0.entries[.anthropic]!.pretend(.saved) }
        setup("setup-2-ai-found", .ai, services(keys: [.anthropic]))
        setup("setup-2-ai-wrong-key", .ai, services()) {
            $0.choose(.anthropic)
            $0.entries[.anthropic]!.pretend(.failed("Anthropic says this key isn’t valid. Copy it again, all of it?"), text: "sk-ant-api03-pretend")
        }
        setup("setup-2-ai-no-credit", .ai, services()) { $0.choose(.anthropic); $0.entries[.anthropic]!.pretend(.noCredit, text: "sk-ant-api03-pretend") }
        setup("setup-2-ai-offline", .ai, services()) { $0.choose(.anthropic); $0.entries[.anthropic]!.pretend(.offline, text: "sk-ant-api03-pretend") }
        setup("setup-2-ai-down", .ai, services()) {
            $0.choose(.anthropic)
            $0.entries[.anthropic]!.pretend(.down("Anthropic isn’t answering. It may be them, not you."), text: "sk-ant-api03-pretend")
        }
        setup("setup-2-ai-other-key", .ai, services()) {
            $0.choose(.openai)
            $0.entries[.openai]!.pretend(.belongsTo(.anthropic), text: "sk-ant-api03-pretend")
        }
        // Claude Code on this Mac, and provider plugins
        let claudeBin = "/Users/you/.local/bin/claude"
        setup("setup-2-ai-claude-code", .ai, services(claude: claudeBin)) { $0.chooseClaudeCode() }
        setup("setup-2-ai-claude-code-answered", .ai, services(claude: claudeBin)) { $0.chooseClaudeCode(); $0.claudeCode.pretend(.ok) }
        setup("setup-2-ai-claude-code-not-signed-in", .ai, services(claude: claudeBin)) {
            $0.chooseClaudeCode()
            $0.claudeCode.pretend(.failed("Claude Code isn’t signed in. Open Terminal, type claude, and sign in there."))
        }
        setup("setup-2-ai-claude-code-missing", .ai, services()) { $0.chooseClaudeCode() }
        let withPlugins = { services(plugins: true, claude: claudeBin) }
        setup("setup-2-ai-plugins-tall", .ai, withPlugins(), tall: true)
        setup("setup-2-ai-plugin-key", .ai, withPlugins(), tall: true) { $0.choosePlugin("acme") }
        setup("setup-2-ai-plugin-key-wrong", .ai, withPlugins(), tall: true) {
            $0.choosePlugin("acme")
            $0.plugins[0].key!.pretend(.failed("Acme AI says this key isn’t valid. Copy it again, all of it?"), text: "acme-pretend-key")
        }
        setup("setup-2-ai-plugin-key-works", .ai, withPlugins(), tall: true) { $0.choosePlugin("acme"); $0.plugins[0].key!.pretend(.saved) }
        setup("setup-2-ai-plugin-oauth", .ai, withPlugins(), tall: true) { $0.choosePlugin("nimbus") }
        setup("setup-2-ai-plugin-oauth-waiting", .ai, withPlugins(), tall: true) { $0.choosePlugin("nimbus"); $0.plugins[1].signIn = .waiting }
        setup("setup-2-ai-plugin-oauth-failed", .ai, withPlugins(), tall: true) {
            $0.choosePlugin("nimbus")
            $0.plugins[1].signIn = .failed("Couldn’t listen for Nimbus’s answer on port 53682. Is another app using it?")
        }
        setup("setup-2-ai-plugin-oauth-signed-in", .ai, services(plugins: true, pluginSignedIn: ["nimbus"]), tall: true) { $0.choosePlugin("nimbus") }
        setup("setup-2-ai-plugin-oauth-fold", .ai, withPlugins()) { $0.choosePlugin("nimbus") }
        setup("setup-3-speech", .speech, services(keys: [.anthropic]))
        setup("setup-3-speech-soniox", .speech, services(keys: [.anthropic])) { $0.choose(.soniox) }
        setup("setup-3-speech-soniox-works", .speech, services(keys: [.anthropic, .soniox]))
        setup("setup-3-speech-wrong-key", .speech, services(keys: [.anthropic])) {
            $0.choose(.soniox)
            $0.entries[.soniox]!.pretend(.failed("Soniox didn’t accept that key. Try copying it again, or use On this Mac for now."), text: "pretend")
        }
        var old = services(keys: [.anthropic])
        old.appleSpeech = false
        setup("setup-3-speech-before-macos-26", .speech, old)
        let mic: Set<Permission> = [.microphone], two: Set<Permission> = [.microphone, .accessibility]
        setup("setup-4-permissions-1-microphone", .permissions, services(keys: [.anthropic]))
        setup("setup-4-permissions-1-microphone-allowed", .permissions, services(keys: [.anthropic], granted: mic))
        setup("setup-4-permissions-2-accessibility", .permissions, services(keys: [.anthropic], granted: mic)) { $0.show(1) }
        setup("setup-4-permissions-2-accessibility-refused", .permissions,
              services(keys: [.anthropic], granted: mic, refused: [.accessibility])) { $0.show(1) }
        setup("setup-4-permissions-3-screen", .permissions, services(keys: [.anthropic], granted: two)) { $0.show(2) }
        setup("setup-4-permissions-3-screen-refused", .permissions,
              services(keys: [.anthropic], granted: two, refused: [.screenRecording])) { $0.show(2) }
        var late = services(keys: [.anthropic], granted: two)
        var switchedOn = false
        late.granted = { $0 == .microphone || $0 == .accessibility || (switchedOn && $0 == .screenRecording) }
        setup("setup-4-permissions-3-screen-reopen", .permissions, late) { model in
            model.show(2)
            switchedOn = true
            model.look()
        }
        setup("setup-4-permissions-4-input", .permissions, services(keys: [.anthropic], granted: three)) { $0.show(3) }
        let all = { services(keys: [.anthropic], granted: Set(Permission.allCases)) }
        setup("setup-4-permissions-4-input-allowed", .permissions, all()) { $0.show(3) }
        setup("setup-5-shortcut", .shortcut, all())
        setup("setup-5-shortcut-works", .shortcut, all()) { $0.shortcutPressed() }
        setup("setup-5-shortcut-taken", .shortcut, all()) { $0.shortcutIsTaken() }
        setup("setup-5-shortcut-unwise", .shortcut, all()) { $0.use(Shortcut(keyCode: 8, modifiers: 256, key: "C")) }
        setup("setup-5-shortcut-right-option", .shortcut, all()) { $0.use(.rightOptionTwice) }
        setup("setup-6-try-getting-ready", .tryIt, all())
        for (name, phase) in [("waiting", TryPhase.waiting), ("listening", .listening),
                              ("heard", .heard("Open Notes and write hello from the")), ("silent", .silent), ("deaf", .deaf),
                              ("not-quite", .notQuite("Open Notes and write hello from the back seat")), ("no-core", .noCore)] {
            setup("setup-6-try-\(name)", .tryIt, all()) { $0.trying = phase }
        }
        setup("setup-7-end", .end, all()) { $0.trying = .worked(SetupModel.sentence((3100, 1200))) }
        setup("setup-7-end-unmeasured", .end, all()) { $0.trying = .worked(SetupModel.sentence(nil)) }

        // Settings
        let file = dir.appendingPathComponent("pretend-memory.json")
        let pretend = [("fact", "You want pages opened in Chrome.", ""), ("fact", "Sam means Sam Okafor, from work.", ""),
                       ("usual", "flat white, oat milk, from the corner place.", "Coffee"),
                       ("skill", "list view first, then by kind.", "Sorting downloads")]
        let items = pretend.enumerated().map { ["id": "m\($0.offset)", "kind": $0.element.0, "text": $0.element.1, "subject": $0.element.2] }
        try? JSONSerialization.data(withJSONObject: ["items": items]).write(to: file)
        let empty = dir.appendingPathComponent("none.json"), broken = dir.appendingPathComponent("broken.json")
        try? Data("{broken".utf8).write(to: broken)

        func settings(_ name: String, _ pane: SettingsPane, _ s: Services, _ memory: URL = empty, tall: Bool = false,
                      _ change: (SettingsModel) -> Void = { _ in }) {
            let model = SettingsModel(s, memory: MemoryStore(file: memory))
            model.pane = pane
            change(model)
            let size = tall ? CGSize(width: SettingsView.size.width, height: 900) : SettingsView.size
            shoot(name, size, SettingsView(model: model, size: size))
        }
        let owner = { services(keys: [.anthropic, .soniox], granted: three) }
        settings("settings-general", .general, owner())
        settings("settings-general-recording", .general, owner()) { $0.pretend(recordingProblem: "Another app already uses ⌃⌥T.") }
        settings("settings-ai", .ai, owner())
        settings("settings-ai-adding", .ai, owner()) { $0.use(.openai) }
        settings("settings-ai-none", .ai, services())
        settings("settings-ai-chatgpt", .ai, owner()) { $0.pretend(chatGPT: .signedIn, chosen: true) }
        settings("settings-ai-chatgpt-welcome", .ai, owner()) { $0.pretend(chatGPT: .signedIn, chosen: true, welcome: true) }
        settings("settings-ai-chatgpt-waiting", .ai, owner()) { $0.pretend(chatGPT: .waiting, chosen: false) }
        let pluginOwner = { (keys: Set<String>, signed: Set<String>) in
            services(keys: [.anthropic, .soniox], granted: three, plugins: true, pluginKeys: keys, pluginSignedIn: signed, claude: claudeBin)
        }
        settings("settings-ai-plugins", .ai, pluginOwner([], []), tall: true)
        settings("settings-ai-plugin-key-adding", .ai, pluginOwner([], []), tall: true) { $0.usePlugin("acme") }
        settings("settings-ai-plugin-key-chosen", .ai, pluginOwner(["acme"], []), tall: true) { $0.usePlugin("acme") }
        settings("settings-ai-plugin-oauth-chosen", .ai, pluginOwner([], ["nimbus"]), tall: true) { $0.pretend(plugin: "nimbus") }
        settings("settings-ai-plugin-oauth-waiting", .ai, pluginOwner([], []), tall: true) { $0.plugins[1].signIn = .waiting }
        settings("settings-ai-claude-code", .ai, pluginOwner([], []), tall: true) { $0.pretendClaudeCode(); $0.claudeCode.pretend(.ok) }
        settings("settings-ai-claude-code-missing", .ai, services(keys: [.anthropic, .soniox], granted: three))
        settings("settings-hearing-apple", .hearing, services(keys: [.anthropic]))
        settings("settings-hearing-soniox", .hearing, owner())
        settings("settings-memory", .memory, owner(), file)
        settings("settings-memory-forgotten", .memory, owner(), file) { $0.memory.forget($0.memory.items[1]) }
        settings("settings-memory-empty", .memory, owner())
        settings("settings-memory-unreadable", .memory, owner(), broken)
        settings("settings-permissions", .permissions, owner())
        shoot("settings-memory-forget-everything", CGSize(width: 400, height: 136), ForgetEverything(count: 4) { _ in })

        // the menu-bar icon at 1x, 4x, on both bars
        shoot("menubar", CGSize(width: 360, height: 360), MenuBarSheet())
        for f in [file, broken] { try? FileManager.default.removeItem(at: f) }
        defaults.removePersistentDomain(forName: suite)
        exit(0)
    }
}

/// The menu-bar glyph in each state: at 18 pt on a light and a dark menu bar, and four times as big.
private struct MenuBarSheet: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Glyph.allCases, id: \.self) { state in
                HStack(spacing: 14) {
                    ForEach([false, true], id: \.self) { dark in
                        if let glyph = Theme.glyph(state.rawValue) {
                            Image(nsImage: glyph).renderingMode(.template)
                                .foregroundStyle(dark ? Color.white : Color.black).opacity(state == .off ? 0.4 : 0.86)
                                .frame(width: 40, height: 24)
                                .background(dark ? Color(hex: 0x1E1E20) : Color(hex: 0xEEF0F3))
                        }
                    }
                    if let glyph = Theme.glyph(state.rawValue) {
                        Image(nsImage: glyph).renderingMode(.template).resizable().frame(width: 18 * 2, height: 18 * 2)
                            .foregroundStyle(Theme.text)
                    }
                    Text(state.rawValue).font(.system(size: 13)).foregroundStyle(Theme.text2)
                }
            }
        }
        .padding(.top, 34).padding(.leading, 20)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Theme.windowBg)
    }
}
