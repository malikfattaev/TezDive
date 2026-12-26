import Foundation

/// Runs the Vocenna core (`vocenna live --control`) as a child process. Because the app starts
/// it, macOS counts the core's microphone, accessibility and screen use as Vocenna's own.
///
/// A release build carries its own Python (Contents/Resources/python); a development build runs
/// the project's .venv. The key reaches the core through its environment only: never as an
/// argument (other programs can list those) and never in the log.
final class Core {
    struct Message {
        let type: String
        let state: String
        let text: String
    }

    private var process: Process?
    private var restarting: Bool?  // whether to listen after it
    private var input: FileHandle?
    private var buffer = Data()
    private let logURL: URL
    var onMessage: ((Message) -> Void)?
    var onExit: (() -> Void)?

    init() {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Vocenna")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        logURL = dir.appendingPathComponent("vocenna.log")
    }

    var logPath: String { logURL.path }
    var isRunning: Bool { process?.isRunning ?? false }

    private static let bundledPython: String? = {
        let path = (Bundle.main.resourcePath ?? "") + "/python/bin/python3"
        return FileManager.default.isExecutableFile(atPath: path) ? path : nil
    }()

    private static let projectDir = (Bundle.main.object(forInfoDictionaryKey: "VocennaProjectDir") as? String) ?? ""

    /// A process that runs `vocenna <arguments>`, or nil when there is no core to run.
    private static func vocenna(_ arguments: [String]) -> Process? {
        let p = Process()
        var env = ProcessInfo.processInfo.environment
        if let python = bundledPython {
            p.executableURL = URL(fileURLWithPath: python)
            p.arguments = ["-m", "vocenna.interface.cli"] + arguments
            for name in env.keys where name.hasPrefix("PYTHON") { env[name] = nil }
            env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
            env["PYTHONSAFEPATH"] = "1"           // never look for modules in the current folder
            env["PYTHONNOUSERSITE"] = "1"
            env["PYTHONDONTWRITEBYTECODE"] = "1"  // a file written into the app breaks its signature
            p.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        } else {
            let exe = projectDir + "/.venv/bin/vocenna"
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

    /// What the user has chosen in the panel.
    private static var settings: [String: String] {
        ["VOCENNA_DONT_ASK": Ask.turnedOff, "VOCENNA_NAME": Name.given,
         "VOCENNA_CALL_BY_NAME": CallByName.isOn ? "1" : "0", "VOCENNA_ANSWERS": Answers.chosen.rawValue]
    }

    /// Returns what is wrong when it can't start.
    func start(listening: Bool) -> String? {
        guard !isRunning else { return nil }
        guard let key = Keychain.get() else { return "No API key" }
        guard let p = Core.vocenna(["live", "--control", "--platform", "macos", "--planner", "anthropic:claude-sonnet-5-5"]
                                   + (listening ? [] : ["--start-off"])) else {
            return "The core is not in \(Core.projectDir)"
        }
        var env = p.environment ?? [:]
        env[Keychain.key] = key
        env.merge(Core.settings) { $1 }
        env["VOCENNA_SPEND"] = Spend.file.path
        env["VOCENNA_MIC_HELPER"] = Bundle.main.bundlePath + "/Contents/MacOS/vocenna-mic"  // the microphone with echo cancellation
        p.environment = env

        let stdin = Pipe(), stdout = Pipe()
        p.standardInput = stdin
        p.standardOutput = stdout
        keepLog()
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        p.standardError = try? FileHandle(forWritingTo: logURL)
        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if !data.isEmpty { DispatchQueue.main.async { self?.consume(data) } }
        }
        p.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                stdout.fileHandleForReading.readabilityHandler = nil
                guard let self else { return }
                self.process = nil
                self.buffer.removeAll()
                if let listening = self.restarting {
                    self.restarting = nil
                    if self.start(listening: listening) == nil { return }
                }
                self.onExit?()
            }
        }
        Core.ignoreBrokenPipe(stdin)
        do { try p.run() } catch { return "Did not start: \(error.localizedDescription)" }
        process = p
        input = stdin.fileHandleForWriting
        return nil
    }

    /// A start begins its log anew. Those of the last few times something was done are kept beside it, to find out
    /// later why it went wrong: on this Mac only, and no more than 20 MB of them.
    private func keepLog(times: Int = 10, bytes: Int = 20_000_000) {
        let files = FileManager.default, dir = logURL.deletingLastPathComponent(), earlier = dir.appendingPathComponent("earlier")
        func size(_ url: URL) -> Int { (try? url.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0 }
        func inside(_ url: URL) -> [URL] {
            ((try? files.contentsOfDirectory(at: url, includingPropertiesForKeys: [.fileSizeKey])) ?? [])
                .sorted { $0.lastPathComponent > $1.lastPathComponent }
        }
        if size(dir.appendingPathComponent("trace.jsonl")) > 0 {
            let name = ISO8601DateFormatter.string(from: Date(), timeZone: .current, formatOptions: [.withFullDate, .withTime])
            let kept = earlier.appendingPathComponent(name)
            try? files.createDirectory(at: kept, withIntermediateDirectories: true)
            for log in inside(dir) where log.pathExtension == "log" || log.pathExtension == "jsonl" {
                try? files.moveItem(at: log, to: kept.appendingPathComponent(log.lastPathComponent))
            }
        }
        var all = 0
        for (i, kept) in inside(earlier).enumerated() {
            all += inside(kept).map(size).reduce(0, +)
            if i >= times || all > bytes { try? files.removeItem(at: kept) }
        }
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

    /// The settings count from now on; it goes on running.
    func useSettings() {
        guard let json = try? JSONEncoder().encode(Core.settings) else { return }
        send("set " + String(decoding: json, as: UTF8.self))
    }

    /// Stop and start again with the key as it is now.
    func restart(listening: Bool) {
        guard isRunning else { return }
        stop()
        restarting = listening
    }

    func stop() {
        restarting = nil
        guard let p = process, p.isRunning else { return }
        send("quit")
        DispatchQueue.global().asyncAfter(deadline: .now() + 4) { if p.isRunning { p.terminate() } }
    }

    /// Ask the provider whether `key` works; `done` gets what is wrong, or nil. The key goes to the
    /// core through a pipe and is not saved.
    static func checkKey(_ key: String, done: @escaping (String?) -> Void) {
        guard let p = vocenna(["check-key"]) else { return done("The core is not in \(projectDir)") }
        let stdin = Pipe(), stdout = Pipe()
        p.standardInput = stdin
        p.standardOutput = stdout
        p.standardError = FileHandle.nullDevice
        ignoreBrokenPipe(stdin)
        DispatchQueue.global(qos: .userInitiated).async {
            var problem: String? = "Could not check the key, try again"
            if (try? p.run()) != nil {
                try? stdin.fileHandleForWriting.write(contentsOf: Data((key + "\n").utf8))
                try? stdin.fileHandleForWriting.close()
                DispatchQueue.global().asyncAfter(deadline: .now() + 15) { if p.isRunning { p.terminate() } }
                let data = stdout.fileHandleForReading.readDataToEndOfFile()
                if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    switch obj["reason"] as? String {
                    case _ where obj["ok"] as? Bool == true: problem = nil
                    case "wrong-key": problem = "The key does not work. Check that you copied all of it"
                    case "no-credit": problem = "This key's account has no money"
                    case "offline": problem = "No internet"
                    default: break
                    }
                }
            }
            DispatchQueue.main.async { done(problem) }
        }
    }
}
