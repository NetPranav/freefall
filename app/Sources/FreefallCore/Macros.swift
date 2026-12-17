import Foundation

public struct VoiceMacro: Equatable, Sendable, Identifiable {
    public let phrase: String
    public let action: String
    public var id: String { phrase }

    public init(phrase: String, action: String) {
        self.phrase = phrase
        self.action = action
    }
}

/// Owner-only persistent store for user-defined instant voice macros (`~/.freefall/macros.json`).
/// Shares the exact JSON schema with Python `MacrosStore`.
public final class MacroStore {
    public struct FilePayload: Codable, Equatable, Sendable {
        public var version: Int = 1
        public var macros: [String: String] = [:]
        public init(version: Int = 1, macros: [String: String] = [:]) {
            self.version = version
            self.macros = macros
        }
    }

    public enum StoreError: Error, Equatable {
        case invalidPhrase
        case invalidAction
        case limitReached
        case folderNotPrivate
        case writeFailed
    }

    public static let maxMacros = 64
    public static let maxPhraseChars = 120
    public static let maxActionChars = 300

    public let directory: URL
    public var url: URL { directory.appendingPathComponent("macros.json") }

    public init(directory: URL = MemoryStore.defaultDirectory) {
        self.directory = directory
    }

    public static func key(_ phrase: String) -> String {
        phrase.split(whereSeparator: \.isWhitespace).joined(separator: " ").lowercased()
    }

    public static func clean(_ text: String, maxChars: Int) -> String? {
        let collapsed = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard !collapsed.isEmpty, collapsed.count <= maxChars else { return nil }
        return collapsed
    }

    public func load() -> [VoiceMacro] {
        guard let data = try? Data(contentsOf: url) else { return [] }
        guard let payload = try? JSONDecoder().decode(FilePayload.self, from: data), payload.version == 1 else {
            return []
        }
        return payload.macros
            .sorted { $0.key.localizedCaseInsensitiveCompare($1.key) == .orderedAscending }
            .prefix(Self.maxMacros)
            .map { VoiceMacro(phrase: $0.key, action: $0.value) }
    }

    @discardableResult
    public func save(phrase: String, action: String) throws -> [VoiceMacro] {
        guard let p = Self.clean(phrase, maxChars: Self.maxPhraseChars) else { throw StoreError.invalidPhrase }
        guard let a = Self.clean(action, maxChars: Self.maxActionChars) else { throw StoreError.invalidAction }
        var dict = Dictionary(uniqueKeysWithValues: load().map { ($0.phrase, $0.action) })
        let k = Self.key(p)
        if let existing = dict.keys.first(where: { Self.key($0) == k }) {
            dict.removeValue(forKey: existing)
        } else if dict.count >= Self.maxMacros {
            throw StoreError.limitReached
        }
        dict[p] = a
        try write(dict)
        return load()
    }

    @discardableResult
    public func remove(phrase: String) throws -> [VoiceMacro] {
        let k = Self.key(phrase)
        var dict = Dictionary(uniqueKeysWithValues: load().map { ($0.phrase, $0.action) })
        for existing in dict.keys where Self.key(existing) == k {
            dict.removeValue(forKey: existing)
        }
        try write(dict)
        return load()
    }

    public func clear() throws {
        if FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.removeItem(at: url)
        }
    }

    private func write(_ dict: [String: String]) throws {
        let fm = FileManager.default
        if dict.isEmpty {
            try clear()
            return
        }
        if !fm.fileExists(atPath: directory.path) {
            try fm.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        }
        let attrs = try fm.attributesOfItem(atPath: directory.path)
        let owner = (attrs[.ownerAccountID] as? NSNumber)?.uint32Value
        let mode = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
        guard owner == getuid(), mode & 0o022 == 0 else { throw StoreError.folderNotPrivate }

        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(FilePayload(version: 1, macros: dict))
        let tmp = directory.appendingPathComponent(".macros.json.tmp")
        try? fm.removeItem(at: tmp)
        guard fm.createFile(atPath: tmp.path, contents: data, attributes: [.posixPermissions: 0o600]) else {
            throw StoreError.writeFailed
        }
        if fm.fileExists(atPath: url.path) {
            _ = try fm.replaceItemAt(url, withItemAt: tmp)
        } else {
            try fm.moveItem(at: tmp, to: url)
        }
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }
}
