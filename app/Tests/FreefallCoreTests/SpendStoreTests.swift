import Foundation
import Testing
@testable import FreefallCore

@Suite struct SpendStoreTests {
    private func tmpDir() throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("hey-spend-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        return dir
    }

    @Test func loadTodayAndReset() throws {
        let dir = try tmpDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let store = SpendStore(directory: dir)
        #expect(store.loadToday().todayCalls == 0)

        let now = Date()
        let key = SpendStore.dayKey(for: now)
        let json = """
        {
          "version": 1,
          "days": {
            "\(key)": {
              "input_tokens": 12000,
              "output_tokens": 400,
              "cost_usd": 0.034,
              "calls": 2,
              "models": {
                "openai:gpt-4o": {
                  "input_tokens": 12000,
                  "output_tokens": 400,
                  "cost_usd": 0.034,
                  "calls": 2
                }
              }
            }
          }
        }
        """
        try Data(json.utf8).write(to: store.url)

        let summary = store.loadToday(date: now)
        #expect(summary.todayCalls == 2)
        #expect(summary.totalTokens == 12_400)
        #expect(summary.costBadge == "$0.03")
        #expect(summary.tokenBadge == "12.4k tok")
        #expect(summary.models.count == 1)
        #expect(SpendSummary.budgetRatio(spent: 0.8, limit: 1.0) == 0.8)

        try store.resetToday(date: now)
        #expect(store.loadToday(date: now).todayCalls == 0)
    }

    @Test func budgetServeArguments() {
        let off = BrainLaunch.Budget(sessionUSD: 0, dailyUSD: 0)
        #expect(off.serveArguments.isEmpty)

        let on = BrainLaunch.Budget(sessionUSD: 1.5, dailyUSD: 5.0)
        #expect(on.serveArguments == ["--session-budget", "1.5000", "--daily-budget", "5.0000"])
    }
}
