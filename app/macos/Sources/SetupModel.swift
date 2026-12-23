import AppKit
import Carbon.HIToolbox

enum SetupStep: Int, CaseIterable {
    case hello, ai, speech, permissions, shortcut, tryIt, end

    /// The steps the stepper shows, in order (`end` is after them all).
    static let shown: [SetupStep] = [.hello, .ai, .speech, .permissions, .shortcut, .tryIt]

    var label: String {
        switch self {
        case .hello: return "Welcome"
        case .ai: return "AI"
        case .speech: return "Hearing"
        case .permissions: return "Permissions"
        case .shortcut: return "Shortcut"
        case .tryIt: return "Try it"
        case .end: return "Done"
        }
    }
}

/// How the first real request is going.
enum TryPhase: Equatable {
    case gettingReady, waiting, listening
    case heard(String)
    case silent                    // listening for a while, nothing recognised
    case deaf                      // the core says no sound reaches it
    case worked(String)            // the measured sentence
    case notQuite(String)          // what was heard
    case noCore
}

/// The state of the first-run window. It knows nothing about windows or views, so it can be tested.
final class SetupModel: ObservableObject {
    let services: Services
    let entries: [Provider: KeyEntry]
    /// "Claude, with Claude Code on this Mac": where `claude` is, and its check.
    let claudeCode: ClaudeCodeChoice
    private let choices: Choices

    @Published private(set) var step = SetupStep.hello
    @Published private(set) var ai: Provider
    @Published var chatGPT = ChatGPTPhase.off
    @Published private(set) var chatGPTWelcome = false  // "You're using your ChatGPT plan", once
    @Published private(set) var usesSoniox = false
    @Published private(set) var granted: Set<Permission> = []
    @Published private(set) var asked: Set<Permission> = []
    /// Permissions get a screen each: which one is showing (0 = Microphone).
    @Published private(set) var page = 0
    @Published private(set) var shortcut: Shortcut
    @Published private(set) var shortcutProblem: String?
    private var shortcutTaken = false  // the one shown does not work; only then is there no going on
    @Published private(set) var shortcutChecked = false
    @Published var trying = TryPhase.gettingReady
    @Published var leaving = false  // the window fades out

    // What the app does when asked; set by SetupWindow's owner.
    var onStartCore: () -> Void = {}
    var onToggle: () -> Void = {}
    var onReopen: () -> Void = {}
    var onOpenLog: () -> Void = {}
    var onFinished: () -> Void = {}
    var setShortcut: (Shortcut) -> Bool = { _ in true }

    /// Screen Recording only counts for an app started after it was switched on.
    private let screenAtLaunch: Bool

    init(_ services: Services) {
        self.services = services
        choices = Choices(defaults: services.defaults)
        ai = choices.ai
        shortcut = Shortcut.saved(in: services.defaults)
        entries = Dictionary(uniqueKeysWithValues: Provider.allCases.map { ($0, KeyEntry($0, services)) })
        claudeCode = ClaudeCodeChoice(services.claudeCode)
        screenAtLaunch = services.granted(.screenRecording)
        for p in Permission.allCases where services.granted(p) { granted.insert(p) }
        for p in Permission.allCases where services.refused(p) { asked.insert(p) }
        if !entries[ai]!.isSaved, let other = Provider.ais.first(where: { entries[$0]!.isSaved }) { ai = other }
        usesSoniox = choices.speech == "soniox" || !services.appleSpeech  // On this Mac unless chosen
        if services.chatGPT.isSignedIn() { chatGPT = .signedIn }
        // ChatGPT is the first choice, and the one chosen when nothing else is set up yet
        chatGPTSelected = choices.usesChatGPT
            || (!Provider.ais.contains { entries[$0]!.isSaved } && services.defaults.string(forKey: "planner") == nil)
        for entry in entries.values { entry.onSaved = { [weak self] in self?.objectWillChange.send() } }
        pluginSelected = choices.pluginID
        claudeCodeSelected = choices.usesClaudeCode
        if pluginSelected != nil || claudeCodeSelected { chatGPTSelected = false }
        claudeCode.onChange = { [weak self] in self?.objectWillChange.send() }
        claudeCode.lookAgain()
        plugins = PluginChoice.choices(services.plugins)
        watchPlugins()
        services.plugins.reload { [weak self] _ in self?.reloadPlugins() }
        step = SetupStep(rawValue: services.defaults.integer(forKey: "setupStep")) ?? .hello
        if step == .end { step = .tryIt }
        page = min(max(services.defaults.integer(forKey: "setupPermission"), 0), Permission.allCases.count - 1)
    }

    // MARK: steps

    var canContinue: Bool {
        switch step {
        case .hello, .end: return true
        case .ai: return aiWorks
        case .speech: return usesSoniox ? entries[.soniox]!.isSaved : true
        case .permissions: return isAllowed(permission) || (permission.isOptional && !needsReopen)
        case .shortcut: return !shortcutTaken
        case .tryIt:
            if case .notQuite = trying { return true }
            return trying == .noCore
        }
    }

    var aiWorks: Bool {
        if let id = pluginSelected { return plugins.first { $0.id == id }?.isReady ?? false }
        if claudeCodeSelected { return claudeCode.isFound }
        return chatGPTSelected ? chatGPT == .signedIn : entries[ai]!.isSaved
    }

    func next() {
        guard canContinue else { return }
        switch step {
        case .ai:
            if let id = pluginSelected { choices.usePlugin(id) } else if claudeCodeSelected { choices.useClaudeCode() } else if chatGPTSelected { choices.useChatGPT() } else { choices.use(ai) }
        case .speech: choices.speech = usesSoniox ? "soniox" : "apple"
        case .permissions where page < Permission.allCases.count - 1: return show(page + 1)
        case .shortcut: shortcutChecked = true
        case .tryIt, .end: return finish()
        default: break
        }
        go(SetupStep(rawValue: step.rawValue + 1)!)
    }

    func back() {
        if step == .permissions, page > 0 { return show(page - 1) }
        if step != .hello { go(SetupStep(rawValue: step.rawValue - 1)!) }
    }

    /// The stepper: a step already done can be opened again; one ahead can't be skipped to.
    func revisit(_ s: SetupStep) { if s.rawValue < step.rawValue, step != .end { go(s) } }

    func go(_ new: SetupStep) {
        // into Permissions: its first screen going forward, its last coming back
        if new == .permissions, new != step { show(new.rawValue < step.rawValue ? Permission.allCases.count - 1 : 0) }
        step = new
        services.defaults.set(new.rawValue, forKey: "setupStep")
        if new == .permissions { look() }
        if new == .tryIt { startTrying() }
    }

    func finish() {
        services.defaults.set(true, forKey: "setupDone")
        services.defaults.removeObject(forKey: "setupStep")
        services.defaults.removeObject(forKey: "setupPermission")
        onFinished()
    }

    // MARK: the AI

    @Published private(set) var chatGPTSelected = false
    /// Provider plugins after the built-in AIs (valid ones only), and the one chosen.
    @Published private(set) var plugins: [PluginChoice] = []
    @Published private(set) var pluginSelected: String?
    @Published private(set) var claudeCodeSelected = false

    func choose(_ provider: Provider) {
        if provider == .soniox { usesSoniox = true; return }
        ai = provider
        (chatGPTSelected, claudeCodeSelected, pluginSelected) = (false, false, nil)
    }

    func chooseClaudeCode() { (chatGPTSelected, claudeCodeSelected, pluginSelected) = (false, true, nil) }

    func chooseApple() { usesSoniox = false }

    func chooseChatGPT() { (chatGPTSelected, claudeCodeSelected, pluginSelected) = (true, false, nil) }

    func choosePlugin(_ id: String) { (chatGPTSelected, claudeCodeSelected, pluginSelected) = (false, false, id) }

    /// The AI rows in the order shown: ChatGPT, Claude, Claude Code, the other keys, the plugins.
    private enum Row: Equatable { case chatGPT, key(Provider), claudeCode, plugin(String) }

    private var rows: [Row] {
        [.chatGPT, .key(.anthropic), .claudeCode] + Provider.ais.dropFirst().map { .key($0) } + plugins.map { .plugin($0.id) }
    }

    /// The chosen row's id in the AI step's list.
    var chosenRow: String {
        switch row {
        case .chatGPT: return "chatgpt"
        case .key(let p): return "key:\(p.rawValue)"
        case .claudeCode: return "claude-code"
        case .plugin(let id): return "plugin:\(id)"
        }
    }

    private var row: Row {
        if let id = pluginSelected { return .plugin(id) }
        return claudeCodeSelected ? .claudeCode : chatGPTSelected ? .chatGPT : .key(ai)
    }

    /// The list as the core reads it now (it is read again when setup opens).
    func reloadPlugins() {
        plugins = PluginChoice.choices(services.plugins, keeping: plugins)
        watchPlugins()
    }

    private func watchPlugins() {
        for p in plugins { p.onChange = { [weak self] in self?.objectWillChange.send() } }
    }

    /// Opens OpenAI's page in the browser; when the browser comes back, checks the plan can be used.
    func signInToChatGPT() {
        chooseChatGPT()
        chatGPT = .waiting
        services.chatGPT.signIn { [weak self] problem in
            guard let self, self.chatGPT == .waiting else { return }
            if let problem { return self.chatGPTFailed(problem) }
            self.checkChatGPT()
        }
    }

    func checkChatGPT() {
        chatGPT = .checking
        services.chatGPT.check { [weak self] answer in
            guard let self, self.chatGPT == .checking else { return }
            guard answer.ok else {
                return self.chatGPTFailed(answer.message.isEmpty ? "ChatGPT couldn’t be checked. Try again." : answer.message)
            }
            if !answer.model.isEmpty { self.choices.chatGPTModel = answer.model }
            self.chatGPT = .signedIn
            self.chatGPTWelcome = !self.services.defaults.bool(forKey: "chatgptWelcomed")
            announce("Signed in. TezDive will use your ChatGPT plan.")
        }
    }

    private func chatGPTFailed(_ words: String) {
        chatGPT = .failed(words)
        announce(words)
    }

    func dismissChatGPTWelcome() {
        chatGPTWelcome = false
        services.defaults.set(true, forKey: "chatgptWelcomed")
    }

    func cancelChatGPT() {
        services.chatGPT.cancel()
        chatGPT = services.chatGPT.isSignedIn() ? .signedIn : .off
    }

    var chatGPTEmail: String? { services.chatGPT.email() }

    /// A key pasted into the wrong row goes to the right one.
    func move(_ key: String, from: Provider, to: Provider) {
        entries[from]!.text = ""
        choose(to)
        entries[to]!.text = key
        entries[to]!.check()
    }

    /// The arrow keys walk the rows.
    func step(by n: Int) {
        if step == .ai {
            let all = rows, i = (all.firstIndex(of: row) ?? 0) + n
            guard all.indices.contains(i) else { return }
            switch all[i] {
            case .chatGPT: chooseChatGPT()
            case .key(let p): choose(p)
            case .claudeCode: chooseClaudeCode()
            case .plugin(let id): choosePlugin(id)
            }
        } else if step == .speech, services.appleSpeech {
            usesSoniox = n > 0
        }
    }

    // MARK: permissions

    /// The permission on screen now.
    var permission: Permission { Permission.allCases[page] }

    /// Opens one permission's screen. The dots above go back to one already passed, not ahead.
    func show(_ i: Int) {
        guard Permission.allCases.indices.contains(i) else { return }
        page = i
        services.defaults.set(i, forKey: "setupPermission")
    }

    var needsReopen: Bool { !screenAtLaunch && granted.contains(.screenRecording) }

    /// Looked at once a second while the step is showing: the ticks follow System Settings.
    func look() {
        let now = Set(Permission.allCases.filter(services.granted))
        let new = now.subtracting(granted)
        if now != granted { granted = now }
        let no = asked.union(Permission.allCases.filter(services.refused))
        if no != asked { asked = no }
        if step == .permissions, new.contains(permission) {
            announce(isAllowed(permission) ? "\(permission.title) allowed" : "\(permission.title) allowed. Reopen TezDive to use it")
        }
    }

    /// Allowed, as the permission's tick shows it (Screen Recording only once it counts).
    func isAllowed(_ p: Permission) -> Bool { granted.contains(p) && !(p == .screenRecording && needsReopen) }

    func ask(_ p: Permission) {
        services.ask(p)
        // macOS shows its own question first; the way round it appears under it a moment later
        DispatchQueue.main.asyncAfter(deadline: .now() + (p == .microphone ? 0 : 1.5)) { [weak self] in
            guard let self, p != .microphone else { return }
            if !self.services.granted(p) { self.asked.insert(p) }
        }
    }

    // MARK: the shortcut

    /// The shortcut in use was pressed while this step was showing.
    func shortcutPressed() {
        shortcutTaken = false
        shortcutProblem = nil
        shortcutChecked = true
        announce("That works.")
    }

    func use(_ new: Shortcut) {
        if let why = new.refusal { shortcutProblem = why; return announce(why) }
        shortcut = new
        guard setShortcut(new) else {
            shortcutChecked = false
            shortcutIsTaken()
            return announce(shortcutProblem!)
        }
        new.save(in: services.defaults)
        shortcutTaken = false
        shortcutProblem = nil
        shortcutChecked = true
    }

    /// The saved shortcut could not be registered when TezDive opened.
    func shortcutIsTaken() {
        shortcutTaken = true
        shortcutProblem = "Another app already uses this one."
    }

    // MARK: the first request

    private var round = 0
    private var notesOpened = false
    private var working = false
    private var timing: (talked: Double, opened: Double)?

    func startTrying() {
        round += 1
        (notesOpened, working, timing) = (false, false, nil)
        trying = .gettingReady
        onStartCore()
        let now = round
        DispatchQueue.main.asyncAfter(deadline: .now() + 60) { [weak self] in
            guard let self, self.round == now, self.trying == .gettingReady else { return }
            self.trying = .noCore
        }
    }

    /// Called with each state the core reports: off, listening, working, ...
    func coreSays(_ state: String) {
        guard step == .tryIt else { return }
        switch state {
        case "off":
            if trying == .gettingReady || trying == .listening || trying == .silent { trying = .waiting } else { settleTry() }
        case "listening":
            if [.gettingReady, .waiting, .deaf].contains(trying) {
                trying = .listening
                let now = round
                DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self] in
                    guard let self, self.round == now, self.trying == .listening else { return }
                    self.trying = .silent
                }
            } else { settleTry() }
        case "working": working = true
        case "stopped": trying = .noCore
        default: break
        }
    }

    func heard(_ words: String) {
        guard step == .tryIt, !words.isEmpty else { return }
        switch trying {
        case .listening, .silent, .waiting: trying = .heard(words)
        case .heard(let before): trying = .heard(words.contains(before) ? words : before + " " + words)
        default: return
        }
        let now = round
        DispatchQueue.main.asyncAfter(deadline: .now() + 25) { [weak self] in
            if self?.round == now { self?.working = true; self?.settleTry() }
        }
    }

    /// `heard "Open Notes" -> ...` and `heard step 2 "write hello" -> ...` in the core's log lines
    static func heard(in line: String) -> String? {
        guard line.hasPrefix("heard "), let from = line.firstIndex(of: "\""), let to = line.range(of: "\" -> ", options: .backwards),
              from < to.lowerBound else { return nil }
        return String(line[line.index(after: from)..<to.lowerBound])
    }

    func cannotHear() { if step == .tryIt { trying = .deaf } }

    func notesIsOpen() {
        guard step == .tryIt else { return }
        if case .heard = trying { notesOpened = true } else if trying == .listening || trying == .silent { notesOpened = true }
    }

    /// Milliseconds from the first word to the last one, and to Notes being open.
    func measured(talked: Double, opened: Double) { timing = (talked, opened) }

    /// The core is done with a request: say how it went.
    private func settleTry() {
        guard case .heard(let words) = trying, working else { return }
        let now = round
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in  // Notes may be opening just now
            guard let self, self.round == now, case .heard = self.trying else { return }
            if self.notesOpened {
                self.trying = .worked(Self.sentence(self.timing))
                self.go(.end)
            } else {
                self.trying = .notQuite(words)
            }
            self.round += 1
        }
    }

    /// Only measured numbers; without them, only what happened.
    static func sentence(_ t: (talked: Double, opened: Double)?) -> String {
        guard let t, t.talked > 0, t.opened > 0 else { return "You said it, and Notes is open." }
        let seconds = { (ms: Double) -> String in
            let s = (ms / 1000).rounded()
            return s < 1 ? "less than a second" : s == 1 ? "1 second" : "\(Int(s)) seconds"
        }
        if t.opened <= t.talked {
            return "You talked for \(seconds(t.talked)). I had Notes open after \(seconds(t.opened).replacingOccurrences(of: " seconds", with: "").replacingOccurrences(of: " second", with: ""))."
        }
        let late = t.opened - t.talked
        return "Notes was open \(late < 750 ? "half a second" : seconds(late)) after you stopped."
    }
}
