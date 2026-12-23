import AppKit

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private var shown: Glyph?  // the picture in the menu bar now
    private let core = Core()
    private let model = PanelModel()
    private var panel: Panel?
    private var hotKey: HotKey?

    private var state = "stopped"  // the core's own word, or: starting, stopped
    private var willListen = false  // once it has started
    private var step = ""          // what it is doing now
    private var trouble: String?   // why it can't go on; cleared when it can

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.mainMenu = editMenu()
        hotKey = HotKey { [weak self] in MainActor.assumeIsolated { self?.toggle() } }
        core.onMessage = { [weak self] m in MainActor.assumeIsolated { self?.handle(m) } }
        core.onExit = { [weak self] in MainActor.assumeIsolated { self?.coreStopped() } }
        model.onToggle = { [weak self] in self?.toggle() }
        model.onReady = { [weak self] in self?.begin() }
        model.onAskChanged = { [weak self] in self?.restartCore() }
        model.onOpenLog = { [weak self] in self.map { _ = NSWorkspace.shared.open(URL(fileURLWithPath: $0.core.logPath)) } }
        model.onCheck = { [weak self] in
            guard let self else { return }
            if self.model.isOpen { self.panel?.toggle() }  // it works on the screen: the panel must not cover it
            self.core.send("check")
        }
        if let button = item.button {
            panel = Panel(model: model, under: button)
            button.target = self
            button.action = #selector(clicked)
            button.sendAction(on: [.leftMouseDown, .rightMouseDown])
        }
        render()
        if isReady { startCore(listening: false) } else { showPanelWhenIconIsThere() }
    }

    func applicationWillTerminate(_ notification: Notification) { core.stop() }

    private func showPanelWhenIconIsThere(tries: Int = 60) {
        if tries > 0, let button = item.button, !Panel.isPlaced(button) {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self] in self?.showPanelWhenIconIsThere(tries: tries - 1) }
        } else {
            panel?.show()
        }
    }

    /// Opening the app again while it runs: there is no window to bring forward, so show the panel.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        panel?.show()
        return false
    }

    private var isReady: Bool { Keychain.get() != nil && Permission.allGranted }

    private func begin() {
        if core.isRunning { restartCore() } else { startCore(listening: false) }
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

    // MARK: what it shows

    private var isOn: Bool { !["off", "starting", "stopped"].contains(state) }

    private var glyph: Glyph {
        if trouble != nil { return .stuck }
        switch state {
        case "off", "starting", "stopped": return .off
        case "confirm": return .needsYou
        default: return .on
        }
    }

    private var status: String {
        if let trouble { return trouble }
        switch state {
        case "starting": return step == "download" ? "Скачиваю распознавание речи, один раз" : "Запускаюсь…"
        case "stopped", "off": return "Не слушаю"
        case "confirm": return "Жду твоё «да»"
        case "working", "thinking", "acting": return step.isEmpty ? "Работаю" : step.count > 48 ? step.prefix(47) + "…" : step
        default: return "Слушаю"
        }
    }

    /// One picture melts into the next.
    private func show(_ new: Glyph) {
        guard let button = item.button, new != shown else { return }
        if shown != nil {
            let fade = CATransition()
            fade.duration = 0.35
            fade.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            button.wantsLayer = true
            button.layer?.add(fade, forKey: "fade")
        }
        shown = new
        button.image = new.image
    }

    private func render() {
        model.isListening = isOn || state == "starting" && willListen
        model.isStarting = state == "starting"
        model.status = trouble != nil || step != "" && state != "listening" || ["starting", "confirm"].contains(state) ? status : ""
        show(glyph)
        item.button?.toolTip = "TezDive: \(status)"
        item.button?.setAccessibilityLabel("TezDive: \(status)")
    }

    // MARK: the core

    private func handle(_ m: Core.Message) {
        if m.type == "state" {
            (state, step) = (m.state, m.text)
            if ["listening", "working"].contains(m.state) { trouble = nil }
            if m.state == "stopped" { trouble = "Остановился: смотри журнал" }
        } else if m.type == "log", m.text.hasPrefix("NOT listening") || m.text.hasPrefix("microphone problem") {
            trouble = Permission.microphone.isGranted ? "Не слышу: микрофон молчит" : "Не слышу: нет доступа к микрофону"
        }
        render()
    }

    private func startCore(listening: Bool) {
        (state, step, trouble, willListen) = ("starting", "", nil, listening)
        if let problem = core.start(listening: listening) { (state, trouble) = ("stopped", problem) }
        render()
    }

    /// With new settings, and listening only if it was.
    private func restartCore() { core.restart(listening: isOn) }

    private func coreStopped() {
        if state != "stopped" { (state, trouble) = ("stopped", trouble ?? "Остановился: смотри журнал") }
        render()
    }

    // MARK: actions

    @objc private func clicked() { panel?.toggle() }

    private func toggle() {
        if !isReady { panel?.show(); return }
        if core.isRunning { core.send("toggle") } else { startCore(listening: true) }
    }
}
