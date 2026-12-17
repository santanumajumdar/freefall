import AudioToolbox
import AVFoundation
import Combine
import Foundation

/// Converts any PCM buffer to 24 kHz mono 16-bit little-endian samples.
public final class PCMConverter {
    public static let outputFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    let converter: AVAudioConverter

    public init?(from input: AVAudioFormat) {
        guard let c = AVAudioConverter(from: input, to: Self.outputFormat) else { return nil }
        // A discrete microphone layout has no speaker positions for a mono
        // downmix. Core Audio may return full buffers of zeros in that case.
        // Take the first input channel, leaving standard layouts unchanged.
        if input.channelCount > 1,
           input.channelLayout?.layoutTag == (kAudioChannelLayoutTag_DiscreteInOrder | input.channelCount) {
            c.channelMap = [0]
        }
        converter = c
    }

    public func convert(_ buffer: AVAudioPCMBuffer) -> [Int16] {
        let ratio = Self.outputFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 32)
        guard let out = AVAudioPCMBuffer(pcmFormat: Self.outputFormat, frameCapacity: capacity) else { return [] }
        var fed = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard err == nil, let p = out.int16ChannelData else { return [] }
        return Array(UnsafeBufferPointer(start: p[0], count: Int(out.frameLength)))
    }
}

/// Collects samples and emits fixed-size chunks (default 40 ms at 24 kHz).
public struct PCMChunker {
    public let samplesPerChunk: Int
    var pending: [Int16] = []

    public init(chunkMs: Int = 40, sampleRate: Int = 24_000) {
        precondition((20...40).contains(chunkMs), "chunks are 20-40 ms")
        samplesPerChunk = sampleRate * chunkMs / 1000
    }

    /// Little-endian PCM16 chunks ready to send.
    public mutating func push(_ samples: [Int16]) -> [Data] {
        pending += samples
        var out: [Data] = []
        while pending.count >= samplesPerChunk {
            let chunk = pending.prefix(samplesPerChunk)
            pending.removeFirst(samplesPerChunk)
            out.append(Self.littleEndian(Array(chunk)))
        }
        return out
    }

    public mutating func flush() -> Data? {
        guard !pending.isEmpty else { return nil }
        defer { pending.removeAll() }
        return Self.littleEndian(pending)
    }

    public static func littleEndian(_ s: [Int16]) -> Data {
        var d = Data(capacity: s.count * 2)
        for v in s {
            let u = UInt16(bitPattern: v)
            d.append(UInt8(u & 0xFF))
            d.append(UInt8(u >> 8))
        }
        return d
    }
}

/// RMS level in 0...1 (dBFS -50...0 mapped linearly), drives the listening rings.
public enum AudioLevel {
    public static func rms(_ s: [Int16]) -> Double {
        guard !s.isEmpty else { return 0 }
        var sum = 0.0
        for v in s { let f = Double(v) / 32768; sum += f * f }
        return (sum / Double(s.count)).squareRoot()
    }

    public static func level(_ s: [Int16]) -> Double {
        let r = rms(s)
        guard r > 0 else { return 0 }
        let db = 20 * log10(r)
        return min(1, max(0, (db + 50) / 50))
    }
}

/// Request access without opening an audio stream.
@MainActor
public final class MicrophonePermission: ObservableObject {
    @Published public private(set) var status: AVAuthorizationStatus
    @Published public private(set) var requesting = false
    private let readStatus: () -> AVAuthorizationStatus
    private let request: () async -> Bool

    public convenience init() {
        self.init(readStatus: { MicStreamer.permission },
                  request: { await AVCaptureDevice.requestAccess(for: .audio) })
    }

    init(readStatus: @escaping () -> AVAuthorizationStatus, request: @escaping () async -> Bool) {
        self.readStatus = readStatus
        self.request = request
        status = readStatus()
    }

    public func refresh() {
        let current = readStatus()
        if current != status { status = current }
    }

    public func resolve(openSettings: () -> Void) async {
        guard !requesting else { return }
        refresh()
        guard status == .notDetermined else {
            openSettings()
            return
        }
        requesting = true
        defer { requesting = false }
        _ = await request()
        refresh()
    }
}

/// Microphone -> 24 kHz mono PCM16 chunks. Starting it opens the mic (and may
/// prompt for permission); nothing starts it until the user holds the talk key.
public final class MicStreamer {
    let engine = AVAudioEngine()
    var converter: PCMConverter?
    var chunker = PCMChunker()
    public var onChunk: ((Data) -> Void)?
    public var onLevel: ((Double) -> Void)?
    public private(set) var running = false
    /// Core Audio device to open; nil = the system default input.
    public var deviceID: UInt32?

    public init() {}

    public static var permission: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }

    public func start() throws {
        guard !running else { return }
        let input = engine.inputNode
        if var id = deviceID, let unit = input.audioUnit {
            // A device that vanished since Settings listed it: keep the default.
            _ = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                     &id, UInt32(MemoryLayout<UInt32>.size))
        }
        let fmt = input.outputFormat(forBus: 0)
        converter = PCMConverter(from: fmt)
        input.installTap(onBus: 0, bufferSize: 1024, format: fmt) { [weak self] buf, _ in self?.handle(buf) }
        do {
            try engine.start()
        } catch {
            // Left in place, this tap makes the next start install a second
            // one on bus 0, and AVAudioEngine raises an uncaught exception.
            input.removeTap(onBus: 0)
            throw error
        }
        running = true
    }

    public func stop() {
        guard running else { return }
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        running = false
        if let tail = chunker.flush() { onChunk?(tail) }
    }

    /// Public so tests can feed generated buffers without a microphone.
    public func handle(_ buf: AVAudioPCMBuffer) {
        if converter == nil { converter = PCMConverter(from: buf.format) }
        guard let samples = converter?.convert(buf), !samples.isEmpty else { return }
        onLevel?(AudioLevel.level(samples))
        for c in chunker.push(samples) { onChunk?(c) }
    }
}

/// Pure Swift energy VAD for local hands-free wake-word listening (24 kHz PCM16).
/// Buffers pre-roll locally during silence so nothing is sent until speech starts.
public struct EnergyGateVAD: Sendable {
    public enum Event: Equatable, Sendable {
        case started
        case audio(Data)
        case ended
    }

    public let sampleRate: Int
    public let marginDb: Double
    public let minDb: Double
    public let startSamples: Int
    public let hangoverSamples: Int
    public let maxUtteranceSamples: Int
    public let preRollChunks: Int

    private var noiseDb: Double = -60.0
    private var active = false
    private var voicedSamples = 0
    private var silentSamples = 0
    private var utteranceSamples = 0
    private var preRoll: [Data] = []

    public init(sampleRate: Int = 24_000, marginDb: Double = 12.0, minDb: Double = -45.0,
                startMs: Int = 120, hangoverMs: Int = 520, maxUtteranceMs: Int = 15_000,
                preRollChunks: Int = 8) {
        self.sampleRate = sampleRate
        self.marginDb = marginDb
        self.minDb = minDb
        self.startSamples = sampleRate * startMs / 1000
        self.hangoverSamples = sampleRate * hangoverMs / 1000
        self.maxUtteranceSamples = sampleRate * maxUtteranceMs / 1000
        self.preRollChunks = preRollChunks
    }

    public mutating func reset() {
        active = false
        voicedSamples = 0
        silentSamples = 0
        utteranceSamples = 0
        preRoll.removeAll()
    }

    public mutating func feed(_ pcmChunk: Data) -> [Event] {
        let count = pcmChunk.count / 2
        guard count > 0 else { return [] }
        let db = Self.dbfs(pcmChunk)
        let voiced = db > max(minDb, noiseDb + marginDb)
        if !active {
            if !voiced { noiseDb = 0.95 * noiseDb + 0.05 * db }
            preRoll.append(pcmChunk)
            if preRoll.count > preRollChunks { preRoll.removeFirst() }
            voicedSamples = voiced ? voicedSamples + count : 0
            guard voicedSamples >= startSamples else { return [] }
            active = true
            silentSamples = 0
            utteranceSamples = 0
            var out: [Event] = [.started]
            for pre in preRoll {
                utteranceSamples += pre.count / 2
                out.append(.audio(pre))
            }
            preRoll.removeAll()
            return out
        }

        utteranceSamples += count
        silentSamples = voiced ? 0 : silentSamples + count
        if silentSamples >= hangoverSamples || utteranceSamples >= maxUtteranceSamples {
            let events: [Event] = [.audio(pcmChunk), .ended]
            reset()
            return events
        }
        return [.audio(pcmChunk)]
    }

    public static func dbfs(_ pcm: Data) -> Double {
        let n = pcm.count / 2
        guard n > 0 else { return -120 }
        let rms: Double = pcm.withUnsafeBytes { raw in
            let bytes = raw.bindMemory(to: UInt8.self)
            var sum = 0.0
            for i in 0..<n {
                let lo = UInt16(bytes[2 * i])
                let hi = UInt16(bytes[2 * i + 1]) << 8
                let sample = Double(Int16(bitPattern: lo | hi)) / 32768.0
                sum += sample * sample
            }
            return (sum / Double(n)).squareRoot()
        }
        return rms > 0 ? 20 * log10(rms) : -120
    }
}
