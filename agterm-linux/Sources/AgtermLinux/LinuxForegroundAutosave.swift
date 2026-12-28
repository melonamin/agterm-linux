import Foundation
import agtermCore

@MainActor
enum LinuxForegroundAutosave {
    private static var cancel: (@MainActor () -> Void)?

    static func start() {
        stop()
        cancel = MainTimer.schedule(after: 300) {
            guard let library = gLibrary, !library.isTerminating else { return }
            let checked = linuxSettingsStore().loadChecked()
            guard checked.restoreModeKnown else { return start() }
            save(library, mode: checked.settings.effectiveRestoreMode)
        }
    }

    static func stop() {
        cancel?()
        cancel = nil
    }

    static func save(_ library: WindowLibrary, mode: RestoreMode) {
        let enabled = LinuxExitCapturePolicy.capturesForegroundOnExit(mode: mode)
        let snapshot = mode == .live ? gZmxForegroundResolver?.captureSnapshot() : nil
        let shell = ProcessInfo.processInfo.environment["SHELL"].map(CommandRestore.basename)
        let windows = library.openIDs()
        func nextWindow(_ index: Int) {
            guard !library.isTerminating else { return }
            guard index < windows.count else { return start() }
            let id = windows[index]
            guard let store = library.store(for: id) else { return nextWindow(index + 1) }
            var changed = store.snapshotUnsaved
            var sessions = store.workspaces.flatMap(\.sessions).makeIterator()
            func nextSession() {
                guard !library.isTerminating else { return }
                guard let session = sessions.next(), library.store(for: id) === store else {
                    if changed, library.store(for: id) === store { store.save() }
                    return nextWindow(index + 1)
                }
                if session.isPersistable, store.session(withID: session.id) === session {
                    for pane in [StatusPane.left, .right] where record(session, pane: pane, enabled: enabled, snapshot: snapshot, shell: shell) {
                        changed = true
                    }
                }
                // Give GTK input and shutdown a turn between process reads.
                cancel = MainTimer.schedule(after: 0, nextSession)
            }
            nextSession()
        }
        nextWindow(0)
    }

    private static func record(_ session: Session, pane: StatusPane, enabled: Bool,
                               snapshot: LinuxZmxForegroundResolver.Snapshot?, shell: String?) -> Bool {
        guard enabled else { return session.hasForegroundSample(pane) && session.recordForegroundSample(nil, pane: pane) }
        let surface = (pane == .left ? session.surface : session.splitSurface) as? GhosttySurface
        let pid: Int32?
        if let surface, !surface.backedByZmx {
            guard pane == .left || session.isSplit else { return session.recordForegroundSample(nil, pane: pane) }
            pid = surface.sampleForegroundPID()
        } else {
            let identity = pane == .left ? session.paneIdentity : session.splitPaneIdentity
            pid = identity.flatMap { snapshot?.foregroundPID(sessionName: ZmxSupport.daemonName(for: $0)) }
        }
        guard let pid else { return false }
        return sample(session, pane: pane, pid: pid, shell: shell)
    }

    /// A failed process read must leave the previous sample intact. Never replay a program in another directory.
    static func sample(_ session: Session, pane: StatusPane, pid: Int32, shell: String?) -> Bool {
        guard let result = program(pid: pid, directory: session.launchDirectory(of: pane), shell: shell) else { return false }
        return session.recordForegroundSample(result.argv, pane: pane)
    }

    struct Sample {
        let argv: [String]?
    }

    static func program(pid: Int32, directory: String, shell: String?) -> Sample? {
        let root = "/proc/\(pid)"
        guard let cwd = try? FileManager.default.destinationOfSymbolicLink(atPath: root + "/cwd"),
              let data = try? Data(contentsOf: URL(fileURLWithPath: root + "/cmdline")),
              let argv = CommandRestore.parseProcCmdline(data) else { return nil }
        let matches = cwd == directory || URL(fileURLWithPath: directory).resolvingSymlinksInPath().path == cwd
        let eligible = matches && !CommandRestore.isIdleShell(argv: argv, extra: shell)
        return Sample(argv: eligible ? argv : nil)
    }
}
