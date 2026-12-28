import Foundation
import agtermCore

/// A fallback mode must never become permission to reap detached Live sessions at next launch.
struct LinuxSettingsStore {
    private let store: SettingsStore

    private let directory: URL

    init(directory: URL) {
        self.directory = directory
        store = SettingsStore(directory: directory)
    }

    func load() -> AppSettings { store.load() }
    func loadChecked() -> (settings: AppSettings, restoreModeKnown: Bool) { store.loadChecked() }

    enum SaveError: Error { case unknownRestoreMode }

    static func failure(_ error: Error, saving preference: String) -> String {
        if error is SaveError { return "Repair settings.json or choose a restore mode before saving preferences" }
        return "could not save " + preference
    }

    func save(_ settings: AppSettings, choosingRestoreMode: Bool = false) throws {
        if !store.loadChecked().restoreModeKnown {
            guard choosingRestoreMode else { throw SaveError.unknownRestoreMode }
            // Preserve settings this version cannot decode, without overwriting an earlier recovery copy.
            let original = directory.appendingPathComponent("settings.json")
            var backup = original.appendingPathExtension("bak")
            if FileManager.default.fileExists(atPath: backup.path) {
                backup = original.appendingPathExtension(UUID().uuidString + ".bak")
            }
            try FileManager.default.copyItem(at: original, to: backup)
        }
        try store.save(settings)
    }
}
