import Foundation
import Testing
@testable import FreefallCore

@Suite struct NvidiaProviderTests {
    @Test func nvidiaNimProviderWiring() {
        let p = BrainLaunch.provider(named: "NVIDIA NIM")
        #expect(p.vendor == "nvidia")
        #expect(p.keyAccount == "NVIDIA_API_KEY")
        #expect(p.defaultModel == "nvidia/nemotron-3.5-super-vl-120b-a12b")

        if case let .send(req, custom) = KeyCheck.plan(provider: "NVIDIA NIM", key: "nvapi-test") {
            #expect(!custom)
            #expect(req.url?.absoluteString == "https://integrate.api.nvidia.com/v1/models")
            #expect(req.value(forHTTPHeaderField: "Authorization") == "Bearer nvapi-test")
        } else {
            Issue.record("expected .send for NVIDIA NIM")
        }

        #expect(Disclosure.plannerName(provider: "NVIDIA NIM", model: "nvidia/nemotron-3.5-super-vl-120b-a12b") == "NVIDIA")
        #expect(Disclosure.plannerName(provider: "NVIDIA NIM", model: "meta/llama-3.2-90b-vision-instruct") == "NVIDIA (Meta model)")
        #expect(BrainLaunch.provider(named: "Local").defaultModel == "qwen2.5vl:3b")
    }
}
