import CGtk
import Foundation
import agtermCore

/// Surfaces whose engine declined the free because a renderer or io thread had not exited: a child that ignores the
/// hangup keeps the io thread waiting, and `ghostty_surface_free` would join it on the main thread and freeze the app.
/// Each stays quarantined, so its callbacks touch nothing, and its free is retried under its own GL context.
@MainActor
final class LinuxSurfaceRetirement {
    static let shared = LinuxSurfaceRetirement()

    private struct Entry {
        let wrapper: GhosttySurface
        let engine: ghostty_surface_t
        let owner: OpaquePointer
        let key: UInt
        let since: Date
        var warned = false
    }

    private var entries: [Entry] = []
    private var cancelSweep: (@MainActor () -> Void)?

    var pendingCount: Int { entries.count }

    func retire(_ wrapper: GhosttySurface, engine: ghostty_surface_t, owner: OpaquePointer, key: UInt) {
        entries.append(Entry(wrapper: wrapper, engine: engine, owner: owner, key: key, since: Date()))
        schedule()
    }

    /// Frees every retired surface whose threads exit within `budget`. Each io thread hangs up its child as it exits,
    /// and nothing sweeps once the app exits, so quit waits here for that hangup; the bound keeps a child that ignores
    /// it from holding quit.
    func drainForQuit(budget: TimeInterval = 1) {
        let deadline = Date().addingTimeInterval(budget)
        while !entries.isEmpty {
            // an exiting io thread reports its child's exit to the app mailbox and blocks while it is full
            GhosttyApp.shared.tick()
            entries.removeAll(where: attempt)
            if entries.isEmpty || Date() >= deadline { break }
            usleep(5000)
        }
        if !entries.isEmpty {
            FileHandle.standardError.write(Data("agterm: quit left \(entries.count) retired surfaces whose threads had not exited\n".utf8))
        }
    }

    /// True once the entry is settled: freed, or left quarantined for good because its display closed.
    private func attempt(_ entry: Entry) -> Bool {
        let result = LinuxRetainedGLTeardown.run(owner: entry.owner,
                                                 steps: entry.wrapper.retainedGLSteps(owner: entry.owner, engine: entry.engine))
        switch result.free {
        case .busy: return false
        case .leaked: return true
        case .ownerCurrent, .noContext:
            gSurfaceQuarantine.release(entry.key).map { record in
                record.storage?.release()
                record.configs.forEach { ghostty_config_free($0) }
            }
            return true
        }
    }

    private func schedule() {
        guard cancelSweep == nil, !entries.isEmpty else { return }
        cancelSweep = MainTimer.schedule(after: 0.02) { [self] in
            cancelSweep = nil
            sweep()
        }
    }

    private func sweep() {
        if let index = entries.firstIndex(where: attempt) { entries.remove(at: index) }
        for index in entries.indices where !entries[index].warned && Date().timeIntervalSince(entries[index].since) > 30 {
            entries[index].warned = true
            FileHandle.standardError.write(Data("agterm: retired surface still waiting for its threads after 30 s\n".utf8))
        }
        schedule()
    }
}
