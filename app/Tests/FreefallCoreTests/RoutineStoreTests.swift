import Foundation
import Testing
@testable import FreefallCore

@Suite struct RoutineStoreTests {
    private func tmpDir() throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("hey-routine-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        return dir
    }

    @Test func saveLoadRemoveAndPermissions() throws {
        let dir = try tmpDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let store = RoutineStore(directory: dir)
        #expect(store.load().isEmpty)

        let plan = RoutinePlan(
            request: "invoice client",
            target: "Billing",
            steps: [
                RoutineStep(action: "type", role: "AXTextField", label: "Client", param: "client"),
                RoutineStep(action: "press", role: "AXButton", label: "Create"),
            ]
        )
        #expect(plan.parameterNames == ["client"])

        let saved = try store.save(name: "  Invoice   Client ", plan: plan)
        #expect(saved.count == 1)
        #expect(saved[0].name == "Invoice Client")

        // Case-insensitive overwrite
        let updated = try store.save(name: "invoice client", plan: plan)
        #expect(updated.count == 1)

        let attrs = try FileManager.default.attributesOfItem(atPath: store.url.path)
        let perms = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
        #expect(perms == 0o600)

        let afterRemove = try store.remove(name: "INVOICE CLIENT")
        #expect(afterRemove.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: store.url.path))
    }

    @Test func enforcesMaxRoutinesLimit() throws {
        let dir = try tmpDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let store = RoutineStore(directory: dir)
        let plan = RoutinePlan(request: "tap", target: "App", steps: [RoutineStep(action: "press", role: "AXButton", label: "OK")])

        for i in 0..<RoutineStore.maxRoutines {
            try store.save(name: "r\(i)", plan: plan)
        }
        #expect(throws: RoutineStore.StoreError.limitReached) {
            try store.save(name: "overflow", plan: plan)
        }
        try store.clear()
        #expect(store.load().isEmpty)
    }
}
