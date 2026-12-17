import Foundation

public struct ModelSpend: Equatable, Sendable, Identifiable {
    public let model: String
    public let inputTokens: Int
    public let outputTokens: Int
    public let costUSD: Double
    public let calls: Int
    public var id: String { model }

    public init(model: String, inputTokens: Int, outputTokens: Int, costUSD: Double, calls: Int) {
        self.model = model
        self.inputTokens = inputTokens
        self.outputTokens = outputTokens
        self.costUSD = costUSD
        self.calls = calls
    }
}

public struct SpendSummary: Equatable, Sendable {
    public let todayCostUSD: Double
    public let todayInputTokens: Int
    public let todayOutputTokens: Int
    public let todayCalls: Int
    public let models: [ModelSpend]

    public static let empty = SpendSummary(todayCostUSD: 0, todayInputTokens: 0, todayOutputTokens: 0, todayCalls: 0, models: [])

    public init(todayCostUSD: Double, todayInputTokens: Int, todayOutputTokens: Int, todayCalls: Int, models: [ModelSpend]) {
        self.todayCostUSD = todayCostUSD
        self.todayInputTokens = todayInputTokens
        self.todayOutputTokens = todayOutputTokens
        self.todayCalls = todayCalls
        self.models = models
    }

    public var totalTokens: Int { todayInputTokens + todayOutputTokens }

    public var costBadge: String {
        if todayCostUSD > 0 && todayCostUSD < 0.01 {
            return String(format: "$%.3f", todayCostUSD)
        }
        return String(format: "$%.2f", todayCostUSD)
    }

    public var tokenBadge: String {
        if totalTokens >= 1_000_000 {
            return String(format: "%.1fM tok", Double(totalTokens) / 1_000_000.0)
        }
        if totalTokens >= 1_000 {
            return String(format: "%.1fk tok", Double(totalTokens) / 1_000.0)
        }
        return "\(totalTokens) tok"
    }

    public static func budgetRatio(spent: Double, limit: Double) -> Double {
        guard limit > 0 else { return 0 }
        return max(0, spent / limit)
    }
}

/// Reads and resets `~/.freefall/spend.json` (shared schema with Python `SpendStore`).
public final class SpendStore {
    private struct FilePayload: Codable {
        var version: Int = 1
        var days: [String: DayBucket] = [:]
    }

    private struct DayBucket: Codable {
        var input_tokens: Int = 0
        var output_tokens: Int = 0
        var cost_usd: Double = 0
        var calls: Int = 0
        var models: [String: ModelBucket] = [:]
    }

    private struct ModelBucket: Codable {
        var input_tokens: Int = 0
        var output_tokens: Int = 0
        var cost_usd: Double = 0
        var calls: Int = 0
    }

    public let directory: URL
    public var url: URL { directory.appendingPathComponent("spend.json") }

    public init(directory: URL = MemoryStore.defaultDirectory) {
        self.directory = directory
    }

    public static func dayKey(for date: Date = Date()) -> String {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: date)
    }

    public func loadToday(date: Date = Date()) -> SpendSummary {
        guard let data = try? Data(contentsOf: url),
              let payload = try? JSONDecoder().decode(FilePayload.self, from: data),
              payload.version == 1,
              let bucket = payload.days[Self.dayKey(for: date)]
        else { return .empty }
        let models = bucket.models
            .map { ModelSpend(model: $0.key, inputTokens: $0.value.input_tokens, outputTokens: $0.value.output_tokens, costUSD: $0.value.cost_usd, calls: $0.value.calls) }
            .sorted { $0.costUSD > $1.costUSD }
        return SpendSummary(
            todayCostUSD: bucket.cost_usd,
            todayInputTokens: bucket.input_tokens,
            todayOutputTokens: bucket.output_tokens,
            todayCalls: bucket.calls,
            models: models
        )
    }

    public func resetToday(date: Date = Date()) throws {
        guard let data = try? Data(contentsOf: url),
              var payload = try? JSONDecoder().decode(FilePayload.self, from: data),
              payload.version == 1
        else { return }
        payload.days.removeValue(forKey: Self.dayKey(for: date))
        if payload.days.isEmpty {
            try? FileManager.default.removeItem(at: url)
            return
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let out = try encoder.encode(payload)
        try out.write(to: url, options: .atomic)
    }
}
