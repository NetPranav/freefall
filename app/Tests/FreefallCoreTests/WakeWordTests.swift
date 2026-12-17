import Foundation
import Testing
@testable import FreefallCore

@Suite struct WakeWordTests {
    @Test func brainLaunchVoiceIncludesWakeWordOnlyWhenSet() {
        let off = BrainLaunch.Voice(local: true, language: "en", model: "")
        #expect(!off.serveArguments.contains("--wake-word"))
        #expect(!off.serveArguments.contains("--wake-window"))

        let on = BrainLaunch.Voice(local: true, language: "en", model: "", wakeWord: "  Hey   Computer ", wakeWindowS: 9)
        #expect(on.serveArguments.contains("--wake-word"))
        #expect(on.serveArguments.contains("Hey Computer"))
        #expect(on.serveArguments.contains("--wake-window"))
        #expect(on.serveArguments.contains("9"))
    }

    @Test func wakeSpeechDetectorSegmentsUtteranceAfterHangover() {
        var detector = WakeSpeechDetector(
            sampleRate: 24_000,
            minDB: -42.0,
            marginDB: 11.0,
            startMs: 80,
            hangoverMs: 120,
            maxUtteranceMs: 2_000,
            preRollChunks: 2
        )

        func makeChunk(amplitude: Int16, samples: Int = 960) -> Data {
            var data = Data(capacity: samples * 2)
            for _ in 0..<samples {
                let u = UInt16(bitPattern: amplitude)
                data.append(UInt8(u & 0xFF))
                data.append(UInt8(u >> 8))
            }
            return data
        }

        let silence = makeChunk(amplitude: 0)
        let speech = makeChunk(amplitude: 4_000)

        // Idle silence never emits
        #expect(detector.feed(silence) == nil)
        #expect(detector.feed(silence) == nil)
        #expect(!detector.active)

        // 80 ms (2 x 40 ms chunks) activates detector with pre-roll
        #expect(detector.feed(speech) == nil)
        #expect(detector.feed(speech) == nil)
        #expect(detector.active)

        // 120 ms (3 x 40 ms chunks) hangover completes utterance
        #expect(detector.feed(silence) == nil)
        #expect(detector.feed(silence) == nil)
        let done = detector.feed(silence)
        #expect(done != nil)
        #expect((done?.count ?? 0) == 5)  // 2 pre-roll/speech chunks + 3 hangover
        #expect(!detector.active)
    }
}
