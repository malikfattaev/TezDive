import AppKit

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let core = Core()
    private let setup = SetupWindow()
    private var hotKey: HotKey?

    private var state = "stopped"  // the core's own word, or: starting, stopped
    private var step = ""          // what it is doing now
    private var trouble: String?   // why it can't go on; cleared when it can
    private var hearing = false

    private let statusLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    private let toggleItem = NSMenuItem(title: "", action: #selector(toggle), keyEquivalent: " ")
    private var askItems: [(Ask, NSMenuItem)] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        NSApp.mainMenu = editMenu()
        hotKey = HotKey { [weak self] in MainActor.assumeIsolated { self?.toggle() } }
        core.onMessage = { [weak self] m in MainActor.assumeIsolated { self?.handle(m) } }
        core.onExit = { [weak self] in MainActor.assumeIsolated { self?.coreStopped() } }
        setup.onDone = { [weak self] in self?.begin() }
        render()
        if isReady { startCore(listening: true) } else { setup.show() }
    }

    func applicationWillTerminate(_ notification: Notification) { core.stop() }

    /// Opening the app again while it runs: there is no window to bring forward, so show this one.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        setup.show()
        return false
    }

    private var isReady: Bool { Keychain.get() != nil && Permission.allGranted }

    private func begin() {
        if core.isRunning { core.restart() } else { startCore(listening: true) }
    }

    // MARK: menu

    private func buildMenu() {
        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        toggleItem.target = self
        toggleItem.keyEquivalentModifierMask = [.control, .option]
        menu.addItem(toggleItem)
        menu.addItem(.separator())
        let ask = NSMenuItem(title: "Спрашивать перед", action: nil, keyEquivalent: "")
        let askMenu = NSMenu()
        askItems = Ask.allCases.map { ($0, add($0.title, #selector(changeAsk(_:)), to: askMenu)) }
        ask.submenu = askMenu
        menu.addItem(ask)
        add("Имена и слова…", #selector(editVocabulary), to: menu)
        add("Ключ и разрешения…", #selector(openSetup), to: menu)
        add("Журнал", #selector(openLog), to: menu)
        menu.addItem(.separator())
        menu.addItem(withTitle: "Выйти", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
    }

    @discardableResult private func add(_ title: String, _ action: Selector, to menu: NSMenu) -> NSMenuItem {
        let item = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
        item.target = self
        return item
    }

    /// Never seen for a menu-bar app, but without it ⌘V would not paste a key into the field.
    private func editMenu() -> NSMenu {
        let main = NSMenu(), edit = NSMenu(title: "Правка"), app = NSMenu()
        app.addItem(withTitle: "Выйти", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        edit.addItem(withTitle: "Вырезать", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Скопировать", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Вставить", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Выбрать всё", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        edit.addItem(withTitle: "Закрыть", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        for menu in [app, edit] {
            let item = NSMenuItem(title: menu.title, action: nil, keyEquivalent: "")
            item.submenu = menu
            main.addItem(item)
        }
        return main
    }

    func menuWillOpen(_ menu: NSMenu) { render() }

    // MARK: what it shows

    private var isOn: Bool { !["off", "starting", "stopped"].contains(state) }

    private var glyph: Glyph {
        if trouble != nil { return .stuck }
        switch state {
        case "off", "starting", "stopped": return .off
        case "confirm": return .needsYou
        case "working", "thinking", "acting": return .working
        default: return hearing ? .hearing : .listening
        }
    }

    private var status: String {
        if let trouble { return trouble }
        switch state {
        case "starting": return "Запускаюсь…"
        case "stopped", "off": return "Не слушаю"
        case "confirm": return "Жду твоё «да»"
        case "working", "thinking", "acting": return step.isEmpty ? "Работаю" : step.count > 48 ? step.prefix(47) + "…" : step
        default: return "Слушаю"
        }
    }

    private func render() {
        toggleItem.title = isOn ? "Не слушать" : "Слушать"
        statusLine.title = status
        for (ask, item) in askItems { item.state = ask.isOn ? .on : .off }
        item.button?.image = glyph.image
        item.button?.toolTip = "TezDive: \(status)"
        item.button?.setAccessibilityLabel("TezDive: \(status)")
    }

    // MARK: the core

    private func handle(_ m: Core.Message) {
        if m.type == "state" {
            hearing = m.state == "hearing"
            if !hearing { (state, step) = (m.state, m.text) }
            if ["listening", "working"].contains(m.state) { trouble = nil }
            if m.state == "stopped" { trouble = "Остановился: смотри журнал" }
        } else if m.type == "log", m.text.hasPrefix("NOT listening") || m.text.hasPrefix("microphone problem") {
            trouble = Permission.microphone.isGranted ? "Не слышу: микрофон молчит" : "Не слышу: нет доступа к микрофону"
        }
        render()
    }

    private func startCore(listening: Bool) {
        (state, trouble) = ("starting", nil)
        if let problem = core.start(listening: listening) { (state, trouble) = ("stopped", problem) }
        render()
    }

    private func coreStopped() {
        if state != "stopped" { (state, trouble) = ("stopped", trouble ?? "Остановился: смотри журнал") }
        render()
    }

    // MARK: actions

    @objc private func toggle() {
        if !isReady { return setup.show() }
        if core.isRunning { core.send("toggle") } else { startCore(listening: true) }
    }

    @objc private func changeAsk(_ sender: NSMenuItem) {
        guard let ask = askItems.first(where: { $0.1 === sender })?.0 else { return }
        ask.isOn.toggle()
        core.restart()
        render()
    }

    @objc private func openSetup() { setup.show() }
    @objc private func openLog() { NSWorkspace.shared.open(URL(fileURLWithPath: core.logPath)) }

    /// Names the recogniser should expect, one per line.
    @objc private func editVocabulary() {
        let url = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/tezdive/vocabulary.txt")
        if !FileManager.default.fileExists(atPath: url.path) {
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? "# Имена и слова, которые я слышу неправильно, по одному на строку.\n".write(to: url, atomically: true, encoding: .utf8)
        }
        NSWorkspace.shared.open([url], withApplicationAt: URL(fileURLWithPath: "/System/Applications/TextEdit.app"),
                                configuration: NSWorkspace.OpenConfiguration())
    }
}

let app = NSApplication.shared
let delegate = MainActor.assumeIsolated { AppDelegate() }
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
