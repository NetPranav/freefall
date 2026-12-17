import Foundation
import Testing
@testable import FreefallCore

@Suite struct MacroStoreTests {
    private func tmpDir() throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("hey-macro-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        return dir
    }

    @Test func saveLoadRemoveAndPermissions() throws {
        let dir = try tmpDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let store = MacroStore(directory: dir)
        #expect(store.load().isEmpty)

        let saved = try store.save(phrase: "  Open   GitHub ", action: "open \"https://github.com\"")
        #expect(saved.count == 1)
        #expect(saved[0].phrase == "Open GitHub")

        // Case-insensitive overwrite
        let updated = try store.save(phrase: "open github", action: "press cmd+t")
        #expect(updated.count == 1)
        #expect(updated[0].action == "press cmd+t")

        let attrs = try FileManager.default.attributesOfItem(atPath: store.url.path)
        let perms = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
        #expect(perms == 0o600)

        let afterRemove = try store.remove(phrase: "OPEN GITHUB")
        #expect(afterRemove.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: store.url.path))
    }

    @Test func enforcesMaxMacrosLimit() throws {
        let dir = try tmpDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let store = MacroStore(directory: dir)
        for i in 0..<MacroStore.maxMacros {
            try store.save(phrase: "macro \(i)", action: "press return")
        }
        #expect(throws: MacroStore.StoreError.limitReached) {
            try store.save(phrase: "overflow", action: "press return")
        }
        try store.clear()
        #expect(store.load().isEmpty)
    }
}
