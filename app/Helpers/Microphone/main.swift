// tezdive-mic: the microphone as raw 16 kHz mono 16-bit PCM on stdout, with macOS voice
// processing turned on. Voice processing is what calls apps use: it subtracts whatever this Mac
// is playing through its speakers (music, a video) from what the microphone hears, so TezDive
// does not take a song for the user's commands. `--raw` turns it off (for comparison).
import AVFoundation

let raw = CommandLine.arguments.contains("--raw")
let engine = AVAudioEngine()
let input = engine.inputNode

if !raw {
    do {
        try input.setVoiceProcessingEnabled(true)
        if #available(macOS 14.0, *) {
            // Do not turn other apps down more than the minimum while we listen.
            input.voiceProcessingOtherAudioDuckingConfiguration =
                AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
        }
    } catch {
        FileHandle.standardError.write("tezdive-mic: voice processing unavailable: \(error)\n".data(using: .utf8)!)
    }
}

let inFormat = input.outputFormat(forBus: 0)
guard inFormat.sampleRate > 0, inFormat.channelCount > 0 else {
    FileHandle.standardError.write("tezdive-mic: no input device\n".data(using: .utf8)!)
    exit(2)
}
let monoFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: inFormat.sampleRate,
                               channels: 1, interleaved: false)!
let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
guard let converter = AVAudioConverter(from: monoFormat, to: outFormat) else {
    FileHandle.standardError.write("tezdive-mic: cannot convert from \(inFormat)\n".data(using: .utf8)!)
    exit(2)
}
let out = FileHandle.standardOutput
signal(SIGPIPE, SIG_DFL)  // the reader went away: just exit

input.installTap(onBus: 0, bufferSize: 1024, format: inFormat) { buffer, _ in
    guard let channels = buffer.floatChannelData, buffer.frameLength > 0,
          let mono = AVAudioPCMBuffer(pcmFormat: monoFormat, frameCapacity: buffer.frameLength) else { return }
    mono.frameLength = buffer.frameLength
    // voice-processed input can have several channels; the first one is the processed voice
    memcpy(mono.floatChannelData![0], channels[0], Int(buffer.frameLength) * MemoryLayout<Float>.size)

    let capacity = AVAudioFrameCount(Double(buffer.frameLength) * 16000.0 / inFormat.sampleRate) + 32
    guard let converted = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: capacity) else { return }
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
    if error == nil, converted.frameLength > 0, let data = converted.int16ChannelData {
        out.write(Data(bytes: data[0], count: Int(converted.frameLength) * 2))
    }
}

do {
    try engine.start()
} catch {
    FileHandle.standardError.write("tezdive-mic: could not start: \(error)\n".data(using: .utf8)!)
    exit(1)
}
FileHandle.standardError.write("tezdive-mic: started (\(raw ? "raw" : "voice processing"), input \(inFormat.sampleRate) Hz, \(inFormat.channelCount) ch)\n".data(using: .utf8)!)
RunLoop.main.run()
