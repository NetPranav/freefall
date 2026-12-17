import Foundation

/// Pure-Swift local energy VAD that segments continuous 24 kHz mono PCM16
/// microphone chunks into discrete speech utterances for hands-free wake word
/// detection without sending idle room audio to any cloud service.
///
/// Tracks an adaptive room noise floor plus steady-noise escape (mirroring
/// Python's `EnergyVAD._steady`), so fans/hum cannot hold an utterance open.
public struct WakeSpeechDetector: Sendable {
    public let sampleRate: Int
    public let minDB: Double
    public let marginDB: Double
    public let startMs: Int
    public let hangoverMs: Int
    public let maxUtteranceMs: Int
    public let preRollChunks: Int
    public let noiseEscapeMs: Int
    public let noiseEscapeDB: Double
    public let noiseSteadyDB: Double

    public private(set) var noiseDB: Double = -55.0
    public private(set) var active = false

    private var hasSeenChunk = false
    private var preRoll: [Data] = []
    private var utterance: [Data] = []
    private var voicedSamples = 0
    private var silentSamples = 0
    private var utteranceSamples = 0
    private var peakDB = -120.0
    private var steadySamples = 0
    private var steadyLo = 0.0
    private var steadyHi = 0.0

    public init(
        sampleRate: Int = 24_000,
        minDB: Double = -48.0,
        marginDB: Double = 9.0,
        startMs: Int = 100,
        hangoverMs: Int = 1_100,
        maxUtteranceMs: Int = 12_000,
        preRollChunks: Int = 15,
        noiseEscapeMs: Int = 1_500,
        noiseEscapeDB: Double = 12.0,
        noiseSteadyDB: Double = 6.0
    ) {
        self.sampleRate = sampleRate
        self.minDB = minDB
        self.marginDB = marginDB
        self.startMs = startMs
        self.hangoverMs = hangoverMs
        self.maxUtteranceMs = maxUtteranceMs
        self.preRollChunks = preRollChunks
        self.noiseEscapeMs = noiseEscapeMs
        self.noiseEscapeDB = noiseEscapeDB
        self.noiseSteadyDB = noiseSteadyDB
    }

    public mutating func reset() {
        active = false
        preRoll.removeAll(keepingCapacity: true)
        utterance.removeAll(keepingCapacity: true)
        voicedSamples = 0
        silentSamples = 0
        utteranceSamples = 0
        peakDB = -120.0
        steadySamples = 0
        steadyLo = 0.0
        steadyHi = 0.0
    }

    public mutating func resetNoiseFloor() {
        noiseDB = -55.0
        hasSeenChunk = false
        reset()
    }

    /// Feed one PCM16 little-endian mono chunk. Returns a completed utterance's
    /// chunks (including pre-roll) when speech ends, or `nil` while listening or
    /// if steady room noise was discarded.
    public mutating func feed(_ chunk: Data) -> [Data]? {
        let samples = chunk.count / 2
        guard samples > 0 else { return nil }
        let db = Self.rmsDBFS(chunk)
        if !hasSeenChunk {
            hasSeenChunk = true
            if db > -90.0 && db < -25.0 {
                noiseDB = min(-30.0, db)
            }
        }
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
            peakDB = voiced ? max(peakDB, db) : -120.0
            if voicedSamples * 1000 >= startMs * sampleRate {
                active = true
                utterance = preRoll
                utteranceSamples = utterance.reduce(0) { $0 + $1.count / 2 }
                preRoll.removeAll(keepingCapacity: true)
                silentSamples = 0
                steadySamples = 0
            }
            return nil
        }

        utterance.append(chunk)
        utteranceSamples += samples
        if voiced {
            peakDB = max(peakDB, db)
            silentSamples = 0
        } else {
            silentSamples += samples
        }
        updateSteady(db: db, voiced: voiced, samples: samples)

        let escaped = noiseEscapeMs > 0 && steadySamples * 1000 >= noiseEscapeMs * sampleRate
        if escaped {
            noiseDB = max(noiseDB, steadyHi)
        }
        let timedOut = utteranceSamples * 1000 >= maxUtteranceMs * sampleRate
        let ended = silentSamples * 1000 >= hangoverMs * sampleRate || escaped || timedOut
        if ended {
            if (escaped || timedOut) && (peakDB - noiseDB < 5.0) {
                noiseDB = max(noiseDB, steadyHi)
                reset()
                return nil
            }
            let completed = utterance
            reset()
            return completed
        }
        return nil
    }

    private mutating func updateSteady(db: Double, voiced: Bool, samples: Int) {
        guard noiseEscapeMs > 0 else { return }
        if !voiced || db > peakDB - noiseEscapeDB {
            steadySamples = 0
            return
        }
        if steadySamples == 0 {
            steadyLo = db
            steadyHi = db
            steadySamples = samples
            return
        }
        let lo = min(steadyLo, db)
        let hi = max(steadyHi, db)
        if hi - lo > noiseSteadyDB {
            steadyLo = db
            steadyHi = db
            steadySamples = samples
            return
        }
        steadyLo = lo
        steadyHi = hi
        steadySamples += samples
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
