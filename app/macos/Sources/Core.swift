import Foundation

/// Runs the TezDive core (`tezdive live --control`) as a child process. Because the app starts
/// it, macOS counts the core's microphone, accessibility and screen use as TezDive's own.
///
/// A release build carries its own Python (Contents/Resources/python); a development build runs
/// the project's .venv. API keys reach the core through its environment only: never as
/// arguments (other programs can list those) and never in the log.
final class Core {
    struct Message {
        let type: String
        let state: String
        let text: String
    }

    struct KeyCheck {
        let ok: Bool
        let reason: String   // "", or wrong-key | no-credit | offline | other
        let message: String  // a plain sentence for the user when not ok
        var model = ""       // chatgpt: the model the plan can use
    }

    private var process: Process?
    private var restarting = false
    private var input: FileHandle?
    private var buffer = Data()
    private let logURL: URL
    var onMessage: ((Message) -> Void)?
    var onExit: ((Int32) -> Void)?
    var captions = false
    /// The ChatGPT access token while the planner is the user's ChatGPT plan; given to the core
    /// through its environment only. It lasts an hour, so the app restarts an idle core with a new one.
    var chatGPTToken: String?
    /// While a provider plugin is the AI: its credential, as `TEZDIVE_PROVIDER_TOKEN_<ID>` (name, value).
    /// The environment only, like the keys; the planner setting is `plugin:<id>`.
    var providerToken: (name: String, value: String)?
    /// While Claude Code is the planner (`claude-code:...`): the absolute path of `claude`.
    var claudeBin: String?

    init() {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/TezDive")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        logURL = dir.appendingPathComponent("tezdive.log")
        Core.importKeysOnce()
    }

    var logPath: String { logURL.path }
    var isRunning: Bool { process?.isRunning ?? false }

    /// The Python inside a release build; nil in a development build.
    static let bundledPython: String? = {
        let path = (Bundle.main.resourcePath ?? "") + "/python/bin/python3"
        return FileManager.default.isExecutableFile(atPath: path) ? path : nil
    }()

    /// Development builds: where the TezDive project (with its .venv) lives. Set at build time,
    /// changeable with `defaults write <bundle id> projectDir /path`.
    static var projectDir: String {
        if let d = UserDefaults.standard.string(forKey: "projectDir"), !d.isEmpty { return d }
        return (Bundle.main.object(forInfoDictionaryKey: "TezDiveProjectDir") as? String) ?? ""
    }

    static func setting(_ key: String, default value: String) -> String {
        let v = UserDefaults.standard.string(forKey: key) ?? ""
        return v.isEmpty ? value : v
    }

    /// KEY=VALUE lines from ~/.config/tezdive/secrets.env, for people who keep their keys there.
    private static func secretsFile() -> [String: String] {
        let url = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/tezdive/secrets.env")
        guard let text = try? String(contentsOf: url, encoding: .utf8) else { return [:] }
        var out: [String: String] = [:]
        for line in text.split(separator: "\n") {
            let s = line.trimmingCharacters(in: .whitespaces)
            guard !s.hasPrefix("#"), let eq = s.firstIndex(of: "=") else { continue }
            var value = String(s[s.index(after: eq)...]).trimmingCharacters(in: .whitespaces)
            if value.count >= 2, let f = value.first, f == value.last, f == "\"" || f == "'" {
                value = String(value.dropFirst().dropLast())
            }
            out[String(s[..<eq]).replacingOccurrences(of: "export ", with: "").trimmingCharacters(in: .whitespaces)] = value
        }
        return out
    }

    /// The app's own keys win over those of secrets.env, and a key deleted in the app is not used at all.
    static func withKeys(_ env: [String: String], file: [String: String], deleted: Set<String>,
                         keychain: (String) -> String?) -> [String: String] {
        var env = env.merging(file) { $1 }
        for name in deleted { env[name] = nil }
        for name in Keychain.names { if let key = keychain(name) { env[name] = key } }
        return env
    }

    /// The first time, copy the keys of secrets.env into the Keychain. Only once, so that a key
    /// deleted in the app does not come back; the file itself is never changed.
    private static func importKeysOnce() {
        guard !UserDefaults.standard.bool(forKey: "keysImported") else { return }
        let file = secretsFile()
        var complete = true
        for name in Keychain.names where Keychain.get(name) == nil && !DeletedKeys.names().contains(name) {
            if let value = file[name], !value.isEmpty { complete = Keychain.set(name, value) && complete }
        }
        if complete { UserDefaults.standard.set(true, forKey: "keysImported") }
    }

    /// A process that runs `tezdive <arguments>`, or nil when there is no core to run.
    private static func tezdive(_ arguments: [String]) -> Process? {
        let p = Process()
        var env = ProcessInfo.processInfo.environment
        if let python = bundledPython {
            p.executableURL = URL(fileURLWithPath: python)
            p.arguments = ["-m", "tezdive.interface.cli"] + arguments
            for name in env.keys where name.hasPrefix("PYTHON") { env[name] = nil }
            env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
            env["PYTHONSAFEPATH"] = "1"           // never look for modules in the current folder
            env["PYTHONNOUSERSITE"] = "1"
            env["PYTHONDONTWRITEBYTECODE"] = "1"  // a file written into the app breaks its signature
            p.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        } else {
            let exe = projectDir + "/.venv/bin/tezdive"
            guard FileManager.default.isExecutableFile(atPath: exe) else { return nil }
            p.executableURL = URL(fileURLWithPath: exe)
            p.arguments = arguments
            env["PATH"] = projectDir + "/.venv/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
            p.currentDirectoryURL = URL(fileURLWithPath: projectDir)
        }
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        return p
    }

    /// Writing to a core that has just died must be an error, not a signal that ends the app.
    private static func ignoreBrokenPipe(_ pipe: Pipe) {
        _ = fcntl(pipe.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
    }

    func start() -> String? {
        guard !isRunning else { return nil }
        let speech = Core.setting("speech", default: "")  // "apple", "soniox", "whisper"; empty: the core chooses
        guard let p = Core.tezdive(
            ["live", "--control", "--start-off", "--platform", "macos",
             "--planner", Core.setting("planner", default: "anthropic:claude-sonnet-5-5"),
             "--talker", Core.setting("talker", default: "anthropic:claude-haiku-5-5"),
             "--whisper", Core.setting("whisper", default: "base.en")]
            + (speech.isEmpty ? [] : ["--stt", speech])
            + (captions ? ["--captions"] : [])) else {
            return "TezDive's core was not found in \(Core.projectDir)/.venv. Rebuild the app from the project folder."
        }
        var env = p.environment ?? [:]
        env["TEZDIVE_SPEED"] = Core.setting("speed", default: "balanced")
        // Off unless the user turns it on: it sends words from the screen to the speech service.
        env["TEZDIVE_SCREEN_HINTS"] = UserDefaults.standard.bool(forKey: "screenHints") ? "1" : "0"
        // the microphone with echo cancellation: the core starts this helper and reads its audio
        let programs = Bundle.main.bundlePath + "/Contents/MacOS"
        env["TEZDIVE_MIC_HELPER"] = programs + "/tezdive-mic"
        env["TEZDIVE_EAR_HELPER"] = programs + "/tezdive-ear"  // Apple's speech recognition
        env["TEZDIVE_RESOURCES"] = Bundle.main.resourcePath   // fonts/ and icons/
        env["TEZDIVE_CHATGPT_TOKEN"] = chatGPTToken
        env = Core.withKeys(env, file: Core.secretsFile(), deleted: DeletedKeys.names(), keychain: Keychain.get)
        for name in env.keys where name.hasPrefix("TEZDIVE_PROVIDER_TOKEN_") { env[name] = nil }  // only the chosen plugin's
        if let token = providerToken { env[token.name] = token.value }
        env["TEZDIVE_CLAUDE_BIN"] = nil
        if let claudeBin { env = ClaudeCLI.environment(claudeBin, env) }
        p.environment = env

        let stdin = Pipe(), stdout = Pipe()
        p.standardInput = stdin
        p.standardOutput = stdout
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        p.standardError = try? FileHandle(forWritingTo: logURL)
        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if !data.isEmpty { DispatchQueue.main.async { self?.consume(data) } }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                stdout.fileHandleForReading.readabilityHandler = nil
                guard let self else { return }
                self.process = nil
                self.buffer.removeAll()
                if self.restarting {
                    self.restarting = false
                    if self.start() == nil { return }
                }
                self.onExit?(proc.terminationStatus)
            }
        }
        Core.ignoreBrokenPipe(stdin)
        do { try p.run() } catch { return "Could not start TezDive's core: \(error.localizedDescription)" }
        process = p
        input = stdin.fileHandleForWriting
        return nil
    }

    private func consume(_ data: Data) {
        buffer.append(data)
        while let nl = buffer.firstIndex(of: 0x0A) {
            let line = buffer.subdata(in: buffer.startIndex..<nl)
            buffer.removeSubrange(buffer.startIndex...nl)
            guard let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else { continue }
            onMessage?(Message(type: obj["t"] as? String ?? "", state: obj["state"] as? String ?? "",
                               text: obj["text"] as? String ?? ""))
        }
    }

    func send(_ word: String) {
        guard isRunning, let data = (word + "\n").data(using: .utf8) else { return }
        try? input?.write(contentsOf: data)
    }

    /// Stop and start again with the settings and keys as they are now. `onExit` is called only
    /// if it does not come back. Returns a problem like `start()`.
    @discardableResult
    func restart() -> String? {
        guard isRunning else { return start() }
        stop()
        restarting = true
        return nil
    }

    /// Ask the provider ("anthropic", "openai", "openrouter", "soniox", or "chatgpt" with an access
    /// token) whether `key` works.
    /// Takes up to 5 seconds; `completion` runs on the main queue. The key is not saved, and goes
    /// to the core through a pipe.
    /// `prepare` may add to the core's environment (Claude Code: where `claude` is).
    static func checkKey(provider: String, key: String, prepare: (([String: String]) -> [String: String])? = nil,
                         completion: @escaping (KeyCheck) -> Void) {
        let failed = KeyCheck(ok: false, reason: "other", message: "TezDive could not check this key.")
        guard let p = tezdive(["check-key", provider]) else { return DispatchQueue.main.async { completion(failed) } }
        if let prepare { p.environment = prepare(p.environment ?? [:]) }
        let stdin = Pipe(), stdout = Pipe()
        p.standardInput = stdin
        p.standardOutput = stdout
        p.standardError = FileHandle.nullDevice
        ignoreBrokenPipe(stdin)
        DispatchQueue.global(qos: .userInitiated).async {
            var result = failed
            if (try? p.run()) != nil {
                try? stdin.fileHandleForWriting.write(contentsOf: Data((key + "\n").utf8))
                try? stdin.fileHandleForWriting.close()
                DispatchQueue.global().asyncAfter(deadline: .now() + 15) { if p.isRunning { p.terminate() } }
                let data = stdout.fileHandleForReading.readDataToEndOfFile()
                if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    result = KeyCheck(ok: obj["ok"] as? Bool ?? false, reason: obj["reason"] as? String ?? "",
                                      message: obj["message"] as? String ?? "", model: obj["model"] as? String ?? "")
                }
            }
            DispatchQueue.main.async { completion(result) }
        }
    }

    /// `tezdive providers --json`: every provider plugin, valid or not. Nil when it couldn't be read.
    /// Runs no plugin code. `done` runs on the main queue.
    static func providers(_ done: @escaping (PluginCatalog?) -> Void) {
        guard let p = tezdive(["providers", "--json"]) else { return DispatchQueue.main.async { done(nil) } }
        let stdout = Pipe()
        p.standardInput = FileHandle.nullDevice
        p.standardOutput = stdout
        p.standardError = FileHandle.nullDevice
        DispatchQueue.global(qos: .userInitiated).async {
            var found: PluginCatalog?
            if (try? p.run()) != nil {
                DispatchQueue.global().asyncAfter(deadline: .now() + 15) { if p.isRunning { p.terminate() } }
                found = PluginCatalog.parse(stdout.fileHandleForReading.readDataToEndOfFile())
            }
            DispatchQueue.main.async { done(found) }
        }
    }

    func stop() {
        restarting = false
        guard let p = process, p.isRunning else { return }
        send("quit")
        DispatchQueue.global().asyncAfter(deadline: .now() + 4) { if p.isRunning { p.terminate() } }
    }
}
