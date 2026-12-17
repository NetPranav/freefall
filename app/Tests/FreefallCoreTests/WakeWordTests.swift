import Foundation
import Testing
@testable import FreefallCore

@Suite struct WakeWordTests {
    @Test func brainLaunchVoiceIncludesWakeWordOnlyWhenSet() {
        let off = BrainLaunch.Voice(local: true, language: "en", model: "")
        #expect(!off.serveArguments.contains("--wake-word"))

        let on = BrainLaunch.Voice(local: true, language: "en", model: "", wakeWord: "  Hey   Computer ")
        #expect(on.serveArguments.contains("--wake-word"))
        #expect(on.serveArguments.contains("Hey Computer"))
    }
}
