import Foundation

/// Owner-only persistent store for saved routines (`~/.freefall/routines.json`).
/// Shares the exact JSON schema with Python `RoutinesStore`.
public final class RoutineStore {
    public struct FilePayload: Codable, Equatable, Sendable {
        public var version: Int = 1
        public var routines: [NamedRoutine] = []
        public init(version: Int = 1, routines: [NamedRoutine] = []) {
            self.version = version
            self.routines = routines
        }
    }

    public enum StoreError: Error, Equatable {
        case invalidName
        case emptySteps
        case limitReached
        case folderNotPrivate
        case writeFailed
    }

    public static let maxRoutines = 32
    public static let maxNameChars = 80

    public let directory: URL
    public var url: URL { directory.appendingPathComponent("routines.json") }

    public init(directory: URL = MemoryStore.defaultDirectory) {
        self.directory = directory
    }

    public static func key(_ name: String) -> String {
        name.split(whereSeparator: \.isWhitespace).joined(separator: " ").lowercased()
    }

    public static func cleanName(_ name: String) -> String? {
        let collapsed = name.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard !collapsed.isEmpty, collapsed.count <= maxNameChars else { return nil }
        return collapsed
    }

    public func load() -> [NamedRoutine] {
        guard let data = try? Data(contentsOf: url) else { return [] }
        guard let payload = try? JSONDecoder().decode(FilePayload.self, from: data), payload.version == 1 else {
            return []
        }
        return Array(payload.routines.prefix(Self.maxRoutines))
    }

    @discardableResult
    public func save(name: String, plan: RoutinePlan) throws -> [NamedRoutine] {
        guard let cleaned = Self.cleanName(name) else { throw StoreError.invalidName }
        guard !plan.steps.isEmpty, !plan.target.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw StoreError.emptySteps
        }
        var items = load()
        let k = Self.key(cleaned)
        let entry = NamedRoutine(name: cleaned, plan: plan)
        if let idx = items.firstIndex(where: { Self.key($0.name) == k }) {
            items[idx] = entry
        } else {
            guard items.count < Self.maxRoutines else { throw StoreError.limitReached }
            items.append(entry)
        }
        try write(items)
        return items
    }

    @discardableResult
    public func remove(name: String) throws -> [NamedRoutine] {
        let k = Self.key(name)
        var items = load()
        items.removeAll { Self.key($0.name) == k }
        try write(items)
        return items
    }

    public func clear() throws {
        if FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.removeItem(at: url)
        }
    }

    private func write(_ items: [NamedRoutine]) throws {
        let fm = FileManager.default
        if items.isEmpty {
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
        let data = try encoder.encode(FilePayload(version: 1, routines: items))
        let tmp = directory.appendingPathComponent(".routines.json.tmp")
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
