import CGtk
import Foundation
import agtermCore

/// Reattaches restored panes that kept running, and routes host-free spawn-pacer grants back to GTK surfaces, without retaining
/// closed panes.
@MainActor
final class LinuxSpawnRegistry {
    let pacer = SpawnPacer(mainTimer: MainTimer.self)
    private struct Entry {
        weak var surface: GhosttySurface?
        var movedDivider = false
    }
    private var entries: [UUID: Entry] = [:]
    private var reattaching: [Entry] = []
    private var daemons: LinuxZmxDaemonForeground.Snapshot?

    init() {
        pacer.onGrant = { [weak self] key in self?.grant(key) }
    }

    func enqueue(_ surface: GhosttySurface, key: UUID, shouldPace: Bool) {
        guard shouldPace else {
            pacer.discard(key)
            return
        }
        entries[key] = Entry(surface: surface)
        surface.useSpawnPacer(pacer, key: key)
    }

    private func grant(_ key: UUID) {
        guard let surface = entries.removeValue(forKey: key)?.surface,
              surface.awaitingSpawnPermit else { return }
        surface.resumePacedSpawn()
    }

    func prioritize(_ surfaces: [GhosttySurface]) {
        pacer.prioritize(surfaces.compactMap(\.spawnKey))
    }

    func cancel(_ key: UUID) {
        entries[key] = nil
        pacer.cancel(key)
    }

    /// A restored pane whose Live daemon kept running has to reattach without its session being opened, and
    /// GTK on its own realizes a page only when it is first shown.
    func reattach(_ surface: GhosttySurface) {
        guard surface.backedByZmx else { return }
        reattaching.append(Entry(surface: surface))
        if reattaching.count == 1 { scheduleNextReattach() }
    }

    /// The windows have to draw and take input between one pane's start and the next.
    private func scheduleNextReattach() {
        MainTimer.schedule(after: 1.0 / 60) { [weak self] in
            guard let self else { return }
            var entry = reattaching[0]
            // A launch seed is gone once its pane has started or been torn down.
            if let surface = entry.surface, surface.launchSeed != nil, let controller = surface.controller {
                // Before its window's first layout a pane has no size to start at.
                if controller.deckAllocationSize().width <= 0
                    || !controller.placeUnopenedDivider(surface.sessionID, moved: &entry.movedDivider) {
                    reattaching.append(entry)
                } else if isRunning(surface) {
                    // `shouldPace` goes by `gZmxRunningNames`, listed at launch, which can have missed this daemon.
                    surface.expediteSpawn()
                    surface.realizeWidgetIfNeeded()
                }
            }
            reattaching.removeFirst()
            if reattaching.isEmpty { daemons = nil } else { scheduleNextReattach() }
        }
    }

    /// The queue shares one walk over every process's sockets; `leader` still reads the daemon's own processes
    /// at each pane's turn.
    private func isRunning(_ surface: GhosttySurface) -> Bool {
        guard let client = gZmxClient, let pane = UUID(uuidString: surface.paneToken) else { return false }
        if daemons?.daemons.isEmpty != false {   // an empty one may be a failed walk
            daemons = LinuxZmxDaemonForeground.snapshot(directory: client.socketDirectory)
        }
        return daemons?.leader(name: ZmxSupport.daemonName(for: pane)) != nil
    }
}

@MainActor
extension AppController {
    /// The pending restore waits for its page to be shown, but an unopened split's programs must start at their
    /// saved sizes. False until GTK has laid the panes out; `moved` stops a later call from replacing a
    /// position GTK has limited.
    func placeUnopenedDivider(_ id: UUID, moved: inout Bool) -> Bool {
        guard splitRatioRestore.isSuppressed(id), let session = store.session(withID: id), session.isSplit,
              let ratio = session.splitRatio, let paned = sessionPanes[id],
              let start = gtk_paned_get_start_child(paned) else { return true }
        let measure = session.splitAxis == .topBottom ? gtk_widget_get_height : gtk_widget_get_width
        let extent = measure(W(paned))
        guard extent > 0 else { return false }
        if !moved {
            moved = true
            gtk_paned_set_position(paned, Int32(panedFraction(ratio, session: id) * Double(extent)))
            // Moving the divider alone does not lay out a page that is not shown.
            gtk_widget_queue_resize(W(paned))
        }
        return measure(start) == gtk_paned_get_position(paned)
    }
}

@MainActor let gSpawnRegistry = LinuxSpawnRegistry()
