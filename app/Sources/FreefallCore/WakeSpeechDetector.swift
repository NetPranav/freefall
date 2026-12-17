import Foundation

/// Pure-Swift local energy VAD that segments continuous 24 kHz mono PCM16
/// microphone chunks into discrete speech utterances for hands-free wake word
/// detection without sending idle room audio to any cloud service.
public struct WakeSpeechDetector: Sendable {
    public let sampleRate: Int
    public let minDB: Double
    public let marginDB: Double
    public let startMs: Int
    public let hangoverMs: Int
    public let maxUtteranceMs: Int
    public let preRollChunks: Int

    public private(set) var noiseDB: Double = -55.0
    public private(set) var active = false

    private var preRoll: [Data] = []
    private var utterance: [Data] = []
    private var voicedSamples = 0
    private var silentSamples = 0
    private var utteranceSamples = 0

    public init(
        sampleRate: Int = 24_000,
        minDB: Double = -42.0,
        marginDB: Double = 11.0,
        startMs: Int = 120,
        hangoverMs: Int = 650,
        maxUtteranceMs: Int = 10_000,
        preRollChunks: Int = 8
    ) {
        self.sampleRate = sampleRate
        self.minDB = minDB
        self.marginDB = marginDB
        self.startMs = startMs
        self.hangoverMs = hangoverMs
        self.maxUtteranceMs = maxUtteranceMs
        self.preRollChunks = preRollChunks
    }

    public mutating func reset() {
        active = false
        preRoll.removeAll(keepingCapacity: true)
        utterance.removeAll(keepingCapacity: true)
        voicedSamples = 0
        silentSamples = 0
        utteranceSamples = 0
    }

    /// Feed one PCM16 little-endian mono chunk. Returns a completed utterance's
    /// chunks (including pre-roll) when speech ends or hits `maxUtteranceMs`.
    public mutating func feed(_ chunk: Data) -> [Data]? {
        let samples = chunk.count / 2
        guard samples > 0 else { return nil }
        let db = Self.rmsDBFS(chunk)
        let threshold = max(minDB, noiseDB + marginDB)
        let voiced = db > threshold

        if !active {
            if !voiced {
                noiseDB = 0.95 * noiseDB + 0.05 * db
            }
            preRoll.append(chunk)
            if preRoll.count > preRollChunks {
                preRoll.removeFirst(preRoll.count - preRollChunks)
            }
            voicedSamples = voiced ? (voicedSamples + samples) : 0
            if voicedSamples * 1000 >= startMs * sampleRate {
                active = true
                utterance = preRoll
                utteranceSamples = utterance.reduce(0) { $0 + $1.count / 2 }
                preRoll.removeAll(keepingCapacity: true)
                silentSamples = 0
            }
            return nil
        }

        utterance.append(chunk)
        utteranceSamples += samples
        silentSamples = voiced ? 0 : (silentSamples + samples)

        if silentSamples * 1000 >= hangoverMs * sampleRate
            || utteranceSamples * 1000 >= maxUtteranceMs * sampleRate
        {
            let completed = utterance
            reset()
            return completed
        }
        return nil
    }

    public static func rmsDBFS(_ pcm: Data) -> Double {
        let count = pcm.count / 2
        guard count > 0 else { return -120.0 }
        var sumSq = 0.0
        pcm.withUnsafeBytes { raw in
            let ptr = raw.bindMemory(to: UInt8.self)
            for i in 0..<count {
                let lo = UInt16(ptr[i * 2])
                let hi = UInt16(ptr[i * 2 + 1]) << 8
                let sample = Int16(bitPattern: lo | hi)
                let norm = Double(sample) / 32768.0
                sumSq += norm * norm
            }
        }
        let meanSq = sumSq / Double(count)
        guard meanSq > 0 else { return -120.0 }
        return 20.0 * log10(sqrt(meanSq))
    }
}
