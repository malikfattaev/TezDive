// tezdive-ear: speech to text with the recogniser that is part of macOS 26 and later. The audio
// stays on this Mac. It opens no microphone and plays nothing: sound comes in on stdin.
//
//   tezdive-ear --check [--locale en-IN]      say whether it can run, and exit
//   tezdive-ear --install [--locale en-IN]    download Apple's language model if it is missing
//   tezdive-ear [--locale en-IN] [--hints] [--pause 0.8]    16 kHz mono signed 16-bit PCM on stdin
//
// With --hints the first line of stdin is a JSON list of words to expect (app names, people);
// the sound follows it. They are not passed as arguments, which other programs can read.
//
// On stdout, one JSON object per line:
//   {"t":"ready","locale":"en-IN"}                        the model is loaded, words may follow
//   {"t":"partial"|"final","text":…,"words":[[w,start,end]…],"at":ms}
//        `final` text is fixed; `partial` is the guess at what follows it and replaces the last
//        partial. Word times, and `at` (how much sound had been read), are milliseconds of
//        audio. A partial has one time for all its words.
//   {"t":"end","at":ms}    nothing new was said for --pause seconds: the utterance is over
//   {"t":"status",…}  {"t":"progress","done":0.4}         for --check and --install
//   {"t":"error","reason":…,"message":…}                  and one of these exit codes:
//        2 wrong arguments   3 unavailable (old macOS, unknown language)   4 model not installed
//        5 not allowed       1 anything else
import AVFoundation
import CoreMedia
import Foundation
import Speech

setvbuf(stdout, nil, _IOLBF, 0)
signal(SIGPIPE, SIG_DFL)  // whoever reads us has gone: stop

func emit(_ object: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys, .withoutEscapingSlashes]),
          let line = String(data: data, encoding: .utf8) else { return }
    print(line)
}

func fail(_ reason: String, _ message: String, _ code: Int32) -> Never {
    emit(["t": "error", "reason": reason, "message": message])
    exit(code)
}

struct Options {
    var mode = "listen", locale = "en-US", hints = false, pause = 0.8
}

var options = Options()
var arguments = CommandLine.arguments.dropFirst().makeIterator()
while let argument = arguments.next() {
    switch argument {
    case "--check": options.mode = "check"
    case "--install": options.mode = "install"
    case "--hints": options.hints = true
    case "--pause":
        guard let value = arguments.next().flatMap(Double.init), value > 0 else { fail("arguments", "--pause needs seconds", 2) }
        options.pause = value
    case "--locale":
        guard let value = arguments.next() else { fail("arguments", "--locale needs a language such as en-IN", 2) }
        options.locale = value
    default: fail("arguments", "unknown argument \(argument)", 2)
    }
}

func readExactly(_ count: Int) -> Data? {
    var out = Data()
    var buffer = [UInt8](repeating: 0, count: count)
    while out.count < count {
        let n = read(STDIN_FILENO, &buffer, count - out.count)
        if n < 0 && errno == EINTR { continue }
        if n <= 0 { return out.isEmpty ? nil : out }
        out.append(buffer, count: n)
    }
    return out
}

func readLine(limit: Int = 1 << 20) -> Data {
    var out = Data()
    while out.count < limit, let byte = readExactly(1), byte[0] != 10 { out.append(byte) }
    return out
}

@available(macOS 26.0, *)
func pieces(_ text: AttributedString) -> [[Any]] {
    text.runs.compactMap { run in
        let word = String(text[run.range].characters)
        guard let range = run.audioTimeRange else { return [word, -1, -1] }
        return [word, Int(range.start.seconds * 1000), Int(range.end.seconds * 1000)]
    }
}

@available(macOS 26.0, *)
func transcriber(_ locale: Locale) -> DictationTranscriber {
    // the dictation model answers a word or so after it is said; SpeechTranscriber, the newer
    // one, answers about once a second, which is too late to act while somebody is speaking
    DictationTranscriber(locale: locale, contentHints: [.shortForm], transcriptionOptions: [.punctuation],
                         reportingOptions: [.volatileResults, .frequentFinalization],
                         attributeOptions: [.audioTimeRange])
}

@available(macOS 26.0, *)
func run(_ options: Options) async throws {
    var wanted = Locale(identifier: options.locale)
    if wanted.region == nil, let here = Locale.current.region {  // "en" in India is en-IN
        let local = Locale(identifier: "\(options.locale)-\(here.identifier)")
        if await DictationTranscriber.supportedLocales.contains(where: { $0.identifier(.bcp47) == local.identifier(.bcp47) }) {
            wanted = local
        }
    }
    guard let locale = await DictationTranscriber.supportedLocale(equivalentTo: wanted) else {
        fail("unavailable", "Apple's speech recognition does not know the language \(options.locale)", 3)
    }
    let name = locale.identifier(.bcp47)
    let module = transcriber(locale)
    let installed = await DictationTranscriber.installedLocales.contains { $0.identifier(.bcp47) == name }
    if options.mode == "check" {
        emit(["t": "status", "available": true, "installed": installed, "locale": name])
        return
    }
    if options.mode == "install" {
        if !installed, let request = try await AssetInventory.assetInstallationRequest(supporting: [module]) {
            let watch = Task {
                while !Task.isCancelled {
                    emit(["t": "progress", "done": (request.progress.fractionCompleted * 100).rounded() / 100])
                    try await Task.sleep(for: .seconds(1))
                }
            }
            defer { watch.cancel() }
            try await request.downloadAndInstall()
        }
        emit(["t": "status", "available": true, "installed": true, "locale": name])
        return
    }
    guard installed else {
        fail("not-installed", "Apple's speech model for \(name) is not on this Mac yet; run tezdive-ear --install --locale \(name)", 4)
    }
    guard let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true),
          await module.availableCompatibleAudioFormats.contains(where: { $0.sampleRate == 16000 && $0.commonFormat == .pcmFormatInt16 })
    else { fail("unavailable", "Apple's speech recognition does not take 16 kHz sound on this Mac", 3) }

    let analyzer = SpeechAnalyzer(modules: [module], options: .init(priority: .userInitiated, modelRetention: .lingering))
    if options.hints, let words = try? JSONSerialization.jsonObject(with: readLine()) as? [String], !words.isEmpty {
        let context = AnalysisContext()
        context.contextualStrings[.general] = words
        try await analyzer.setContext(context)
    }
    let (input, feed) = AsyncStream<AnalyzerInput>.makeStream()
    try await analyzer.prepareToAnalyze(in: format)
    let clock = Clock()
    let results = Task {
        for try await result in module.results {
            let text = String(result.text.characters)
            clock.heard(text, final: result.isFinal)
            emit(["t": result.isFinal ? "final" : "partial", "text": text, "words": pieces(result.text), "at": clock.ms])
            if result.isFinal && clock.over(options.pause) { emit(["t": "end", "at": clock.ms]) }
        }
    }
    try await analyzer.start(inputSequence: input)
    emit(["t": "ready", "locale": name])

    // reading blocks, so it has a thread of its own
    Thread.detachNewThread {
        while let data = readExactly(3200) {  // 100 ms
            let frames = AVAudioFrameCount(data.count / 2)
            guard frames > 0, let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames) else { continue }
            buffer.frameLength = frames
            data.withUnsafeBytes { _ = memcpy(buffer.int16ChannelData![0], $0.baseAddress!, Int(frames) * 2) }
            feed.yield(AnalyzerInput(buffer: buffer))
            if clock.add(Double(frames) / 16000, pause: options.pause) {
                // left alone it settles the last words about two seconds after they were said
                Task { try? await analyzer.finalize(through: nil) }
            }
        }
        feed.finish()
        Task { try? await analyzer.finalizeAndFinishThroughEndOfInput() }
    }
    try await results.value  // ends with the sound, or throws when the recogniser gives up
}

/// How much sound has been read, and when the words last changed.
final class Clock: @unchecked Sendable {
    private let lock = NSLock()
    private var total = 0.0, changed = 0.0, text = "", open = false, asked = false

    var ms: Int { lock.withLock { Int(total * 1000) } }

    /// True once per utterance: when its words have not changed for `pause` seconds.
    func add(_ seconds: Double, pause: Double) -> Bool {
        lock.withLock {
            total += seconds
            guard open, !asked, total - changed >= pause else { return false }
            asked = true
            return true
        }
    }

    func heard(_ new: String, final: Bool) {
        lock.withLock {
            if final { text = "" } else if new != text { (text, changed, open, asked) = (new, total, true, false) }
        }
    }

    /// True once, when the words are final and the pause has passed.
    func over(_ pause: Double) -> Bool {
        lock.withLock {
            guard open, total - changed >= pause else { return false }
            open = false
            return true
        }
    }
}

if #available(macOS 26.0, *) {
    do {
        try await run(options)
    } catch {
        let e = error as NSError
        switch SFSpeechRecognizer.authorizationStatus() {  // only looks: asks nobody
        case .denied, .restricted:
            fail("not-allowed", "macOS does not let TezDive recognise speech: allow it in System Settings > "
                 + "Privacy & Security > Speech Recognition", 5)
        default:
            fail("failed", "\(e.localizedDescription) (\(e.domain) \(e.code))", 1)
        }
    }
} else {
    fail("unavailable", "Apple's on-device speech recognition needs macOS 26 or later", 3)
}
