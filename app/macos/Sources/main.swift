import AppKit
import Carbon.HIToolbox

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let core = Core()
    private let setup = SetupWindow()
    private lazy var settings = SettingsWindow()
    private var hotKey: HotKey?
    private var shortcut = Shortcut.saved(in: .standard)
    private var shortcutTaken = false

    private var state = "starting"     // the core's own word, or: starting, stopped, setup
    private var step = ""              // what it is doing now
    private var trouble: String?       // why it can't go on; cleared when it can
    private var hearing = false
    private var wantsListening = false  // a toggle asked for before the core was ready

    private let statusLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    private let toggleItem = NSMenuItem(title: "Start Listening", action: #selector(toggle), keyEquivalent: "")
    private let paceMenu = NSMenu()

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        NSApp.mainMenu = mainMenu()
        shortcutTaken = !register(shortcut)

        core.onMessage = { [weak self] in self?.handle($0) }
        core.onExit = { [weak self] in self?.coreStopped($0) }
        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didLaunchApplicationNotification, NSWorkspace.didActivateApplicationNotification] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
                if app?.bundleIdentifier == "com.apple.Notes" { self?.setup.model?.notesIsOpen() }
            }
        }
        setup.prepare = { [weak self] in self?.connect($0) }
        setup.onClosed = { [weak self] in self?.setupClosed() }
        settings.model.onCoreChange = { [weak self] in self?.restart() }
        settings.model.onMenuChange = { [weak self] in self?.render() }
        settings.model.onEditWords = { [weak self] in self?.editVocabulary() }
        settings.model.setShortcut = { [weak self] in self?.change(to: $0) ?? false }

        Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in self?.renewToken() }
        // a plugin's sign-in (key, OAuth or none) is in its manifest: read the list before deciding
        if Choices(defaults: .standard).pluginID != nil {
            render()
            PluginCatalogStore.shared.reload { [weak self] _ in self?.decideAtLaunch() }
        } else if usesClaudeCode, ClaudeCLI.saved() == nil {
            render()
            ClaudeCLI.locate { [weak self] _ in self?.decideAtLaunch() }  // it may have moved
        } else {
            decideAtLaunch()
            PluginCatalogStore.shared.reload()
        }
    }

    private func decideAtLaunch() {
        if isReady { UserDefaults.standard.set(true, forKey: "setupDone") }  // it worked before there was a setup
        if !UserDefaults.standard.bool(forKey: "setupDone") {
            state = "setup"
            render()
            setup.show()
        } else if isReady {
            startCore()
        } else {
            state = "stopped"
            render()
            showWhatIsMissing()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        core.stop()
    }

    // MARK: what is needed before it can work

    private var usesChatGPT: Bool { Choices(defaults: .standard).usesChatGPT }

    /// The provider plugin chosen as the AI, if it is still a valid one.
    private var plugin: PluginInfo? {
        Choices(defaults: .standard).pluginID.flatMap { PluginCatalogStore.shared.catalog.plugin($0) }
    }

    private var usesClaudeCode: Bool { Choices(defaults: .standard).usesClaudeCode }

    private var hasAI: Bool {
        if usesChatGPT { return ChatGPTAccount.shared.isSignedIn }
        if usesClaudeCode { return ClaudeCLI.saved() != nil }
        if Choices(defaults: .standard).pluginID != nil {
            guard let p = plugin else { return false }
            switch p.auth.kind {
            case "key": return !(Keychain.get(PluginAccounts.keychainName(p.id)) ?? "").isEmpty
            case "oauth": return PluginAccounts.shared.isSignedIn(p.id)
            default: return true
            }
        }
        let planner = UserDefaults.standard.string(forKey: "planner") ?? ""
        if !planner.isEmpty, !Provider.ais.contains(where: { planner.hasPrefix($0.rawValue + ":") }) { return true }  // set by hand
        return !(Keychain.get(Choices(defaults: .standard).ai.keyName) ?? "").isEmpty
    }

    private var isReady: Bool { hasAI && Permission.missingRequired.isEmpty }

    private func showWhatIsMissing() {
        if setup.isOpen || !UserDefaults.standard.bool(forKey: "setupDone") { setup.show() } else {
            settings.show(hasAI ? .permissions : .ai)
        }
    }

    // MARK: setup

    private func connect(_ model: SetupModel) {
        if shortcutTaken { model.shortcutIsTaken() }
        model.setShortcut = { [weak self] in self?.change(to: $0) ?? false }
        model.onStartCore = { [weak self] in self?.restart(listenAgain: false) }
        model.onToggle = { [weak self] in self?.toggle() }
        model.onReopen = { relaunch() }
        model.onOpenLog = { [weak self] in self?.openLog() }
    }

    private func setupClosed() {
        if isReady, !core.isRunning, UserDefaults.standard.bool(forKey: "setupDone") { startCore() }
        render()
    }

    // MARK: the shortcut

    private func register(_ new: Shortcut) -> Bool {
        hotKey = nil  // let go of the old one first: registering the same keys twice fails
        if new.isDoubleTap { return true }  // the core listens for that one
        hotKey = HotKey(keyCode: new.keyCode, modifiers: new.modifiers) { [weak self] in self?.shortcutPressed() }
        return hotKey != nil
    }

    private func change(to new: Shortcut) -> Bool {
        guard register(new) else {
            shortcutTaken = !register(shortcut)
            return false
        }
        (shortcut, shortcutTaken) = (new, false)
        render()
        return true
    }

    private func shortcutPressed() {
        if let model = setup.model, setup.isOpen, model.step.rawValue < SetupStep.tryIt.rawValue {
            if model.step == .shortcut { model.shortcutPressed() } else { setup.show() }
            return
        }
        toggle()
    }

    // MARK: menu

    private func buildMenu() {
        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        toggleItem.target = self
        menu.addItem(toggleItem)
        menu.addItem(.separator())
        let pace = NSMenuItem(title: "Pace", action: nil, keyEquivalent: "")
        for (title, value) in [("Fast", "fast"), ("Balanced", "balanced"), ("Deliberate", "deliberate")] {
            let item = add(title, #selector(setPace(_:)), to: paceMenu)
            item.representedObject = value
        }
        pace.submenu = paceMenu
        menu.addItem(pace)
        add("What TezDive Remembers…", #selector(openMemory), to: menu)
        add("Settings…", #selector(openSettings), ",", to: menu)
        menu.addItem(.separator())
        let help = NSMenuItem(title: "Help", action: nil, keyEquivalent: "")
        let helpMenu = NSMenu()
        add("Words I get wrong…", #selector(editVocabulary), to: helpMenu)
        add("Set up again…", #selector(setUpAgain), to: helpMenu)
        add("Open the log", #selector(openLog), to: helpMenu)
        add("Restart TezDive", #selector(restartFromMenu), to: helpMenu)
        help.submenu = helpMenu
        menu.addItem(help)
        menu.addItem(withTitle: "Quit TezDive", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
    }

    @discardableResult private func add(_ title: String, _ action: Selector, _ key: String = "", to menu: NSMenu) -> NSMenuItem {
        let item = menu.addItem(withTitle: title, action: action, keyEquivalent: key)
        item.target = self
        return item
    }

    /// Never seen for a menu-bar app, but without it ⌘V would not paste a key into a field.
    private func mainMenu() -> NSMenu {
        let main = NSMenu()
        let app = NSMenu(), edit = NSMenu(title: "Edit"), window = NSMenu(title: "Window")
        add("Settings…", #selector(openSettings), ",", to: app)
        app.addItem(withTitle: "Quit TezDive", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        window.addItem(withTitle: "Minimise", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        window.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        for menu in [app, edit, window] {
            let item = NSMenuItem(title: menu.title, action: nil, keyEquivalent: "")
            item.submenu = menu
            main.addItem(item)
        }
        return main
    }

    // MARK: what it shows

    private var isOn: Bool { !["off", "starting", "stopped", "setup"].contains(state) }

    /// The picture in the menu bar. Solid means busy: front is you, back is TezDive.
    private var glyph: String {
        if trouble != nil { return "stuck" }
        switch state {
        case "confirm": return "needs-you"
        case "working", "thinking", "acting": return hearing ? "both" : "working"
        case "off", "starting", "stopped", "setup": return "off"
        default: return hearing ? "hearing" : "listening"
        }
    }

    private var status: String {
        if let trouble { return trouble }
        switch state {
        case "setup": return "Not set up yet"
        case "starting": return "Getting ready…"
        case "stopped": return "Stopped. Start listening to try again."
        case "off": return "Off"
        case "confirm": return "Waiting for your yes"
        case "paused": return "You’ve got it · say “carry on”"
        case "working", "thinking", "acting":
            return step.isEmpty ? "Working" : step.count > 48 ? step.prefix(47) + "…" : step
        default: return "Listening"
        }
    }

    private var shown = ""
    private var lastChange = Date.distantPast
    private var waitingToDraw = false

    private func render() {
        toggleItem.title = isOn ? "Stop Listening" : "Start Listening"
        toggleItem.keyEquivalent = shortcut.menuKey
        toggleItem.keyEquivalentModifierMask = shortcut.menuFlags
        statusLine.title = status
        statusLine.image = dot(for: glyph)
        item.button?.toolTip = "TezDive: \(status)"
        item.button?.setAccessibilityLabel("TezDive: \(status)")
        let pace = Core.setting("speed", default: "balanced")
        for item in paceMenu.items { item.state = (item.representedObject as? String) == pace ? .on : .off }
        drawGlyph()
    }

    /// The small dot before the state in the menu: green when on, coral while TezDive acts or waits
    /// for you, orange when stuck, grey when off.
    private func dot(for glyph: String) -> NSImage {
        let colour: NSColor
        switch glyph {
        case "listening", "hearing": colour = .systemGreen
        case "working", "both", "needs-you": colour = NSColor(name: nil) {
            $0.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? NSColor(hex: 0xFF7A5A) : NSColor(hex: 0xE8603C)
        }
        case "stuck": colour = .systemOrange
        default: colour = .tertiaryLabelColor
        }
        let image = NSImage(size: NSSize(width: 8, height: 8), flipped: false) { rect in
            colour.setFill()
            NSBezierPath(ovalIn: rect).fill()
            return true
        }
        image.accessibilityDescription = nil
        return image
    }

    /// At most one change every 0.3 s, always ending on the newest.
    private func drawGlyph() {
        let name = glyph
        guard name != shown, !waitingToDraw else { return }
        let wait = 0.3 - Date().timeIntervalSince(lastChange)
        if wait > 0 {
            waitingToDraw = true
            DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in
                self?.waitingToDraw = false
                self?.drawGlyph()
            }
            return
        }
        (shown, lastChange) = (name, Date())
        item.button?.image = Theme.glyph(name)
        item.button?.appearsDisabled = name == "off"
    }

    func menuWillOpen(_ menu: NSMenu) { render() }

    // MARK: the core

    private func handle(_ m: Core.Message) {
        switch m.type {
        case "state":
            let first = state == "starting"
            if m.state == "hearing" { hearing = true } else {
                hearing = false  // (sent again with the next word)
                state = m.state
                step = m.text
            }
            if m.state == "listening" || m.state == "working" { trouble = nil }
            if first && wantsListening {  // the shortcut was pressed while it was loading
                wantsListening = false
                core.send("toggle")
            }
            setup.model?.coreSays(m.state)
        case "log":
            if m.text.hasPrefix("NOT listening") || m.text.hasPrefix("microphone problem") {
                trouble = Permission.microphone.isGranted ? "Can’t hear: no sound from the microphone" : "Can’t hear: the microphone is blocked"
                setup.model?.cannotHear()
            } else if let said = SetupModel.heard(in: m.text) {
                setup.model?.heard(said)
            }
        case "timing":  // text: "<ms from first to last word> <ms from first word to the first action>"
            let ms = m.text.split(separator: " ").compactMap { Double($0) }
            if ms.count == 2 { setup.model?.measured(talked: ms[0], opened: ms[1]) }
        default:
            break
        }
        render()
    }

    /// With the ChatGPT plan, a token good for a while goes to the core first (it can't refresh one).
    private func startCore() {
        state = "starting"
        trouble = nil
        core.providerToken = nil
        core.claudeBin = nil
        if usesClaudeCode {
            core.chatGPTToken = nil
            guard let claude = ClaudeCLI.saved() else { return stopFor("Claude Code isn’t on this Mac any more. Install it, or choose another AI.") }
            core.claudeBin = claude
            return launchCore()
        }
        if Choices(defaults: .standard).pluginID != nil {
            core.chatGPTToken = nil
            return startWithPlugin()
        }
        guard usesChatGPT else {
            core.chatGPTToken = nil
            return launchCore()
        }
        render()
        ChatGPTAccount.shared.freshToken(minimumLife: 45 * 60) { [weak self] token, problem in
            guard let self else { return }
            guard let token else {
                self.core.stop()
                self.state = "stopped"
                self.trouble = problem ?? ChatGPTAuth.signInAgain
                self.setup.model?.coreSays("stopped")
                return self.render()
            }
            self.core.chatGPTToken = token
            self.launchCore()
        }
    }

    /// A plugin's credential goes to the core as TEZDIVE_PROVIDER_TOKEN_<ID>: its key, or an OAuth
    /// access token refreshed first when it is getting old; nothing for "none".
    private func startWithPlugin() {
        guard let p = plugin else { return stopFor("The AI plugin you chose can’t be used now. Choose another in Settings.") }
        switch p.auth.kind {
        case "key":
            guard let key = Keychain.get(PluginAccounts.keychainName(p.id)), !key.isEmpty else { return stopFor("No AI connected") }
            core.providerToken = (p.tokenEnv, key)
            launchCore()
        case "oauth":
            render()
            PluginAccounts.shared.freshToken(p, margin: 45 * 60) { [weak self] token, problem in
                guard let self else { return }
                guard let token else { return self.stopFor(problem ?? "\(p.title) needs you to sign in again.") }
                self.core.providerToken = (p.tokenEnv, token)
                self.launchCore()
            }
        default:
            launchCore()
        }
    }

    private func stopFor(_ problem: String) {
        core.stop()
        state = "stopped"
        trouble = problem
        setup.model?.coreSays("stopped")
        render()
    }

    /// ChatGPT's and OAuth plugins' access tokens run out and the core can't renew them: while the
    /// core is idle, give it a new one before the old one runs short (a quiet restart, as after a
    /// change in Settings).
    private func renewToken() {
        guard core.isRunning, state == "off", !wantsListening, tokenRunsShort(chatGPT: 20 * 60, plugin: 20 * 60) else { return }
        startCore()
    }

    private func tokenRunsShort(chatGPT: Double, plugin margin: Double) -> Bool {
        let now = Date().timeIntervalSince1970
        if usesChatGPT { return ChatGPTAccount.shared.expiresAt - now < chatGPT }
        // without a refresh token a restart wouldn't bring a newer one
        guard let p = plugin, p.auth.kind == "oauth", PluginAccounts.shared.canRefresh(p.id) else { return false }
        return PluginOAuth.refreshDue(expiresAt: PluginAccounts.shared.expiresAt(p.id), lifetime: PluginAccounts.shared.lifetime(p.id),
                                      now: now, margin: margin)
    }

    private var chatGPTTokenIsShort: Bool { tokenRunsShort(chatGPT: 15 * 60, plugin: 15 * 60) }

    private func launchCore() {
        if let problem = core.restart() {  // starts it when it isn’t running
            NSLog("TezDive: %@", problem)
            state = "stopped"
            trouble = "Part of TezDive is missing. Install it again."
            setup.model?.coreSays("stopped")
        }
        render()
    }

    private func coreStopped(_ code: Int32) {
        hearing = false
        state = "stopped"
        if code != 0 { trouble = "Stopped. Start listening to try again." }
        setup.model?.coreSays("stopped")
        render()
    }

    /// The core reads its keys and settings when it starts, so a change means a quiet restart.
    private func restart(listenAgain: Bool = true) {
        if listenAgain, isOn { wantsListening = true }
        guard isReady else {
            if core.isRunning { core.stop() }
            if !hasAI { trouble = "No AI connected" }
            return render()
        }
        startCore()
    }

    // MARK: actions

    @objc private func toggle() {
        if !isReady {
            if !hasAI { trouble = "No AI connected" } else { trouble = "\(Permission.missingRequired[0].title) is switched off" }
            render()
            return showWhatIsMissing()
        }
        if !core.isRunning || (state == "off" && chatGPTTokenIsShort) {
            wantsListening = true
            startCore()
        } else if state == "starting" {
            wantsListening.toggle()
        } else {
            core.send("toggle")
        }
    }

    @objc private func setPace(_ sender: NSMenuItem) { settings.model.pace = sender.representedObject as? String ?? "balanced" }
    @objc private func openMemory() { settings.show(.memory) }
    @objc private func openSettings() { settings.show() }
    @objc private func setUpAgain() { setup.show(at: .hello) }
    @objc private func restartFromMenu() { restart() }
    @objc private func openLog() { NSWorkspace.shared.open(URL(fileURLWithPath: core.logPath)) }

    /// Words the user wants recognised (their name, contacts, products): one per line.
    @objc private func editVocabulary() {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/tezdive")
        let file = dir.appendingPathComponent("vocabulary.txt")
        if !FileManager.default.fileExists(atPath: file.path) {
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let help = "# One word or name per line (your name, people you mention, product names).\n"
                + "# With Soniox as your ears, this list is sent to Soniox so the words are heard correctly.\n"
                + "# Choose Help > Restart TezDive after editing.\n"
            try? help.write(to: file, atomically: true, encoding: .utf8)
        }
        let editor = URL(fileURLWithPath: "/System/Applications/TextEdit.app")
        NSWorkspace.shared.open([file], withApplicationAt: editor, configuration: NSWorkspace.OpenConfiguration())
    }
}

// `TezDive --pictures <folder>`: every screen and state as PNGs, drawn off screen.
if let i = CommandLine.arguments.firstIndex(of: "--pictures"), CommandLine.arguments.count > i + 1 {
    Pictures.run(CommandLine.arguments[i + 1])
}

// `TezDive --mic-test <seconds> <file> [--raw]`: record the microphone helper to a file and exit.
// Lets the echo cancellation be measured with the app's own microphone permission.
if let i = CommandLine.arguments.firstIndex(of: "--mic-test"), CommandLine.arguments.count > i + 2 {
    let path = CommandLine.arguments[i + 2]
    FileManager.default.createFile(atPath: path, contents: nil)
    let helper = Process()
    helper.executableURL = URL(fileURLWithPath: Bundle.main.bundlePath + "/Contents/MacOS/tezdive-mic")
    helper.arguments = CommandLine.arguments.contains("--raw") ? ["--raw"] : []
    helper.standardOutput = try? FileHandle(forWritingTo: URL(fileURLWithPath: path))
    try? helper.run()
    Thread.sleep(forTimeInterval: Double(CommandLine.arguments[i + 1]) ?? 5)
    helper.terminate()
    exit(0)
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)  // menu bar only: no Dock icon
app.run()
