import Foundation
import Testing
import agtermCore
@testable import AgtermLinux

struct LinuxRecoveryTests {
    @Test(arguments: ["{bad", #"{"restoreMode":"future"}"#])
    func protectDetachedSessions(json: String) throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let file = dir.appendingPathComponent("settings.json")
        try json.write(to: file, atomically: true, encoding: .utf8)
        let store = LinuxSettingsStore(directory: dir)
        var settings = store.load()
        settings.sidebarWorkspaceWeight = "bold"
        #expect(throws: LinuxSettingsStore.SaveError.unknownRestoreMode) { try store.save(settings) }
        #expect(try String(contentsOf: file, encoding: .utf8) == json)
        settings.restoreMode = .live
        try store.save(settings, choosingRestoreMode: true)
        let backup = file.appendingPathExtension("bak")
        #expect(try String(contentsOf: backup, encoding: .utf8) == json)
        #expect(store.loadChecked().restoreModeKnown)
        #expect(store.load().effectiveRestoreMode == .live)
        try store.save(store.load())
        #expect(store.load().effectiveRestoreMode == .live)
    }

    @Test(arguments: [0, 1, 64, 255])
    func negotiatePageFiles(status: Int32) throws {
        let attach = try LinuxPageAttach(host: "test", target: "page")
        var calls = [[String]]()
        let result = attach.run { argv in
            calls.append(argv)
            return RemoteCommandResult(status: calls.count == 1 ? status : 0, stdout: "", stderr: "")
        }
        #expect(calls[0].joined().contains("--accept-files"))
        #expect(calls.count == (status == 64 ? 2 : 1))
        if status == 64 { #expect(!calls.last!.joined().contains("--accept-files")) }
        #expect(result.status == (status == 64 ? 0 : status))
    }
}
