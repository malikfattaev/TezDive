// vocenna-mic: the microphone as raw 16 kHz mono 16-bit PCM on stdout.
//
// While another program plays sound, macOS voice processing is on. It is what calls apps use: it
// subtracts what this Mac plays through its speakers (music, a video) from what the microphone
// hears, so Vocenna does not take a song for the user's commands. It runs a neural network all the
// time it is on (a fifth of a processor core), so in silence, and with headphones, whose sound the
// microphone does not hear, the plain microphone is used instead.
// A line on stdin says that Vocenna is about to speak itself: then it is turned on at once.
// With `--played N`, what the Mac plays through its speakers is written to the file descriptor N in the same
// form, for as long as it plays: pieces of it get through, and are recognised by it.
// `--raw` never turns it on, `--voice` always has it on (for comparison).
import AudioToolbox
import AVFoundation
import ScreenCaptureKit

func say(_ text: String) {
    FileHandle.standardError.write("vocenna-mic: \(text)\n".data(using: .utf8)!)
}

/// Whether the microphone can hear a program other than this one play sound.
enum Playing {
    private static func number(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
                               _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> UInt32 {
        var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope,
                                                 mElement: kAudioObjectPropertyElementMain)
        var value: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value) == noErr ? value : 0
    }

    @available(macOS 14.4, *)
    private static var programs: [AudioObjectID] {
        let system = AudioObjectID(kAudioObjectSystemObject)
        var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList,
                                                 mScope: kAudioObjectPropertyScopeGlobal,
                                                 mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(system, &address, 0, nil, &size) == noErr else { return [] }
        var found = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(system, &address, 0, nil, &size, &found) == noErr else { return [] }
        return Array(found.prefix(Int(size) / MemoryLayout<AudioObjectID>.size))
    }

    /// A headset (its microphone is the one in use), or headphones in the Mac's own socket.
    private static func isHeadphones(_ speakers: AudioObjectID) -> Bool {
        let microphone = number(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultInputDevice)
        return number(microphone, kAudioDevicePropertyTransportType) == kAudioDeviceTransportTypeBluetooth
            || number(speakers, kAudioDevicePropertyDataSource, kAudioObjectPropertyScopeOutput) == 0x6864_706E  // 'hdpn'
    }

    /// `soon`: a sound is about to begin.
    static func now(soon: Bool) -> Bool {
        let speakers = number(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice)
        guard !isHeadphones(speakers) else { return false }
        guard !soon else { return true }
        guard #available(macOS 14.4, *) else { return true }  // cannot be told there
        guard number(speakers, kAudioDevicePropertyDeviceIsRunningSomewhere) != 0 else { return false }
        return programs.contains {
            number($0, kAudioProcessPropertyIsRunningOutput) != 0 && number($0, kAudioProcessPropertyPID) != UInt32(getpid())
        }
    }
}

let written = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!

/// The microphone as it is. The queue converts to our format and follows the chosen device by itself.
final class PlainMicrophone {
    private var queue: AudioQueueRef?

    init(heard: @escaping (Data) -> Void) throws {
        var status = AudioQueueNewInputWithDispatchQueue(
            &queue, written.streamDescription, 0, DispatchQueue(label: "microphone")) { queue, buffer, _, _, _ in
            if buffer.pointee.mAudioDataByteSize > 0 {
                heard(Data(bytes: buffer.pointee.mAudioData, count: Int(buffer.pointee.mAudioDataByteSize)))
            }
            AudioQueueEnqueueBuffer(queue, buffer, 0, nil)
        }
        guard status == noErr, let queue else { throw NSError(domain: NSOSStatusErrorDomain, code: Int(status)) }
        for _ in 0..<4 {
            var buffer: AudioQueueBufferRef?
            AudioQueueAllocateBuffer(queue, 960, &buffer)  // 30 ms
            if let buffer { AudioQueueEnqueueBuffer(queue, buffer, 0, nil) }
        }
        status = AudioQueueStart(queue, nil)
        guard status == noErr else {
            AudioQueueDispose(queue, true)
            throw NSError(domain: NSOSStatusErrorDomain, code: Int(status))
        }
    }

    func stop() {
        if let queue { AudioQueueDispose(queue, true) }
        queue = nil
    }
}

/// The microphone without what this Mac plays.
final class EchoCancellingMicrophone {
    private let engine = AVAudioEngine()

    init(heard: @escaping (Data) -> Void) throws {
        let input = engine.inputNode
        try input.setVoiceProcessingEnabled(true)
        // Do not turn other apps down more than the minimum while we listen.
        input.voiceProcessingOtherAudioDuckingConfiguration =
            AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0,
              let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: format.sampleRate, channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: mono, to: written)
        else { throw NSError(domain: "no input device", code: 2) }
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            if let data = Self.convert(buffer, as: mono, through: converter) { heard(data) }
        }
        try engine.start()
    }

    func stop() {
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
    }

    private static func convert(_ buffer: AVAudioPCMBuffer, as format: AVAudioFormat, through converter: AVAudioConverter) -> Data? {
        guard let channels = buffer.floatChannelData, buffer.frameLength > 0,
              let mono = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: buffer.frameLength) else { return nil }
        mono.frameLength = buffer.frameLength
        // there are several channels; the first one is the processed voice
        memcpy(mono.floatChannelData![0], channels[0], Int(buffer.frameLength) * MemoryLayout<Float>.size)

        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * written.sampleRate / format.sampleRate) + 32
        guard let converted = AVAudioPCMBuffer(pcmFormat: written, frameCapacity: capacity) else { return nil }
        var fed = false
        var error: NSError?
        converter.convert(to: converted, error: &error) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return mono
        }
        guard error == nil, converted.frameLength > 0, let data = converted.int16ChannelData else { return nil }
        return Data(bytes: data[0], count: Int(converted.frameLength) * 2)
    }
}

/// What this Mac plays, as it is before the volume. macOS counts it as a recording of the screen, which Vocenna is
/// allowed; no picture is asked for.
final class MacSound: NSObject, SCStreamOutput, SCStreamDelegate {
    private let output: FileHandle
    private var stream: SCStream?
    private var wanted = false
    private var refused = false

    init(output: FileHandle) { self.output = output }

    func turn(_ on: Bool) {
        guard on != wanted, !refused else { return }
        wanted = on
        if on { Task { @MainActor in await start() } } else { stop() }
    }

    private func stop() {
        stream?.stopCapture { _ in }
        stream = nil
    }

    @MainActor private func start() async {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
            guard let display = content.displays.first else { return refused = true }
            let settings = SCStreamConfiguration()
            settings.capturesAudio = true
            settings.sampleRate = Int(written.sampleRate)
            settings.channelCount = 1
            (settings.width, settings.height) = (2, 2)
            settings.minimumFrameInterval = CMTime(value: 60, timescale: 1)
            let new = SCStream(filter: SCContentFilter(display: display, excludingWindows: []), configuration: settings, delegate: self)
            try new.addStreamOutput(self, type: .audio, sampleHandlerQueue: DispatchQueue(label: "played"))
            guard wanted, stream == nil else { return }
            stream = new
            try await new.startCapture()
            say("hears what the Mac plays")
        } catch {
            refused = true  // (asking again would only ask the user again)
            stream = nil
            say("cannot hear what the Mac plays: \(error.localizedDescription)")
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        DispatchQueue.main.async { [self] in
            guard self.stream === stream else { return }
            (self.stream, wanted) = (nil, false)  // (a display came or went: again at the next look)
        }
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sample.isValid else { return }
        try? sample.withAudioBufferList { list, _ in
            guard let first = list.first, let data = first.mData else { return }
            let count = Int(first.mDataByteSize) / MemoryLayout<Float>.size
            let samples = UnsafeBufferPointer(start: data.assumingMemoryBound(to: Float.self), count: count)
            let whole = samples.map { Int16(max(-1, min(1, $0)) * 32767) }
            output.write(whole.withUnsafeBytes { Data($0) })
        }
    }
}

/// Listens with one of the two, and again when no sound comes any more (another device was
/// plugged in or chosen).
final class Listener {
    private static let patience = 1.5  // seconds

    private var stopNow: (() -> Void)?
    private(set) var cancelsEcho = false
    private let lock = NSLock()
    private var lastHeard = Date.distantPast

    var isOn: Bool { stopNow != nil && lock.withLock { Date().timeIntervalSince(lastHeard) < Self.patience } }

    func start(cancelsEcho wanted: Bool) throws {
        stopNow?()
        stopNow = nil
        lock.withLock { lastHeard = Date() }
        let heard: (Data) -> Void = { [unowned self] data in
            lock.withLock { lastHeard = Date() }
            FileHandle.standardOutput.write(data)
        }
        cancelsEcho = wanted
        if wanted, let microphone = try? EchoCancellingMicrophone(heard: heard) {
            stopNow = microphone.stop
        } else {
            stopNow = try PlainMicrophone(heard: heard).stop
        }
        lock.withLock { lastHeard = Date() + 2 }  // it may take a while to begin
        say(wanted ? "started, echo cancelled" : "started")
    }
}

signal(SIGPIPE, SIG_DFL)  // the reader went away: just exit
let always: Bool? = CommandLine.arguments.contains("--raw") ? false : CommandLine.arguments.contains("--voice") ? true : nil
let microphone = Listener()
let played = CommandLine.arguments.firstIndex(of: "--played").flatMap { CommandLine.arguments.dropFirst($0 + 1).first }
    .flatMap { Int32($0) }.map { MacSound(output: FileHandle(fileDescriptor: $0)) }
var lastPlayed = Date.distantPast
var changedAt: Date?  // since when the other kind of microphone has been wanted
var speaksUntil = Date.distantPast  // Vocenna has said that it begins to speak before this
var failures = 0

/// Turns echo cancelling on when something plays for a second (the change itself loses half a second
/// of what is said: not for the sound of a message), and off after some seconds of silence.
func look() {
    let soon = Date() < speaksUntil
    let plays = Playing.now(soon: soon)
    if plays { lastPlayed = Date() }
    played?.turn(Date().timeIntervalSince(lastPlayed) < 5)
    var wanted = always ?? plays
    if microphone.isOn, wanted != microphone.cancelsEcho {
        let since = changedAt ?? Date()
        changedAt = since
        if !soon, Date().timeIntervalSince(since) < (wanted ? 1 : 5) { wanted.toggle() }
    } else {
        changedAt = nil
    }
    guard !microphone.isOn || microphone.cancelsEcho != wanted else { return }
    changedAt = nil
    do {
        try microphone.start(cancelsEcho: wanted)
        failures = 0
    } catch {
        failures += 1
        say("could not start: \(error)")
        if failures == 10 { exit(1) }  // (a device that is just being changed is back in a moment)
    }
}

FileHandle.standardInput.readabilityHandler = { input in
    guard !input.availableData.isEmpty else { return input.readabilityHandler = nil }  // nobody will write
    DispatchQueue.main.async {
        speaksUntil = Date() + 3
        look()
    }
}
look()
let timer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in look() }
timer.tolerance = 0.1
RunLoop.main.run()
