import CGtk
import Foundation
import agtermCore

@MainActor
extension AppController {
    func remoteLinkLost(_ notice: RemoteLinkNotice, surface: GhosttySurface) {
        guard let pane = UUID(uuidString: surface.paneToken),
              notice.nonce == ZmxLeadBook.shared.states[pane]?.attachment.nonce,
              let session = store.session(withID: surface.sessionID), let host = session.remoteHost,
              session.surface === surface || session.splitSurface === surface else { return }
        let state = ZmxLeadBook.shared.states[pane]
        let cover = state?.role != nil || state?.reattaching == true
        let reclaim = state?.reclaimAfterDrop
        let claim = ZmxLeadBook.shared.takeClaim(pane: pane)
        ZmxLeadBook.shared.forget(pane: pane)
        if claim { ZmxLeadBook.shared.claimOnReport(pane: pane) }
        store.clearProgress(token: surface.progressToken, reason: .linkLost)
        store.remotePaneHeld(pane, forSession: session.id)
        remoteHeldExits.paneHeld(surface, forSession: session.id)
        RemoteReconnectBook.shared.wait(pane: pane, session: session.id, host: host, cover: cover, reclaim: reclaim, now: Date())
        surface.syncLeadCover()
        surface.refreshReconnectNote()
        store.leadRoleChanged()
        scheduleRemoteTick()
    }

    func retryRemoteLinksNow() {
        RemoteReconnectBook.shared.retryAllNow(now: Date())
        for client in remoteClients.values { client.retryNow(); client.tick() }
        tickReconnects()
    }

    func retryRemotePane(_ surface: GhosttySurface, keycode: UInt32) -> Bool {
        guard let pane = UUID(uuidString: surface.paneToken), RemoteReconnectBook.shared.waiting(pane: pane) else { return false }
        if RemoteReconnectBook.shared.entries[pane]?.cover == true { ZmxLeadBook.shared.claimOnReport(pane: pane) }
        LinuxLeaderState.shared.consumed.insert(keycode)
        RemoteReconnectBook.shared.retryNow(pane: pane, now: Date())
        tickReconnects()
        return true
    }

    /// A click on the reconnect note retries now and never takes the lead.
    func retryRemotePaneClicked(_ surface: GhosttySurface) {
        guard let pane = UUID(uuidString: surface.paneToken), RemoteReconnectBook.shared.waiting(pane: pane) else { return }
        surface.grabFocus(supersedingPopoverCapture: true)
        RemoteReconnectBook.shared.retryNow(pane: pane, now: Date())
        tickReconnects()
    }

    func tickReconnects() {
        let book = RemoteReconnectBook.shared
        for pane in book.entries.keys {
            guard let entry = book.entries[pane],
                  let session = store.session(withID: entry.session) ?? store.pendingCloseSession(withID: entry.session) else { continue }
            let surface = session.paneIdentity == pane ? session.surface : session.splitPaneIdentity == pane ? session.splitSurface : nil
            (surface as? GhosttySurface)?.refreshReconnectNote()
        }
        for pane in book.due(now: Date()) {
            guard let entry = book.entries[pane],
                  let owner = gWindows.values.first(where: { $0.store.session(withID: entry.session) != nil || $0.store.pendingCloseSession(withID: entry.session) != nil }),
                  let session = owner.store.session(withID: entry.session) ?? owner.store.pendingCloseSession(withID: entry.session),
                  session.paneRole(forIdentity: pane) != nil,
                  let argv = try? RemoteSession.probeCommand(host: entry.host) else {
                book.cancel(pane: pane)
                continue
            }
            let expected = (session.paneIdentity == pane ? session.surface : session.splitSurface) as? GhosttySurface
            let catalogOwned = session.remotePresentation?.binding.catalogOwned == true
            let complete: @MainActor (RemoteCommandResult) -> Void = { [weak owner] result in
                guard let entry = book.finished(pane: pane, ok: result.status == 0, stderr: result.stderr, now: Date()),
                      let owner else { return }
                guard let row = owner.store.session(withID: entry.session),
                      !catalogOwned || owner.store.catalogState == .connected,
                      let surface = (row.paneIdentity == pane ? row.surface : row.splitSurface) as? GhosttySurface,
                      surface === expected,
                      owner.reattachPane(surface, claim: false, cover: entry.cover, reclaim: entry.reclaim) else {
                    book.wait(pane: pane, session: entry.session, host: entry.host, cover: entry.cover, reclaim: entry.reclaim, now: Date())
                    return
                }
                owner.store.remotePaneResumed(pane, forSession: entry.session)
            }
            if catalogOwned {
                guard let catalog = LinuxRemoteCatalogs.windows[owner.windowID] else {
                    book.cancel(pane: pane)
                    continue
                }
                catalog.runPooled(argv, deadline: 10, completion: complete)
            } else {
                LinuxRemoteCatalog.run(argv, deadline: 10, completion: complete)
            }
        }
    }
}

@MainActor
extension GhosttySurface {
    func refreshReconnectNote() {
        let entry = UUID(uuidString: paneToken).flatMap { RemoteReconnectBook.shared.entries[$0] }
        if let entry {
            if reconnectNote == nil {
                let label = OpaquePointer(gtk_label_new(nil))
                gtk_widget_add_css_class(W(label), "view")
                gtk_widget_set_halign(W(label), GTK_ALIGN_FILL)
                gtk_widget_set_valign(W(label), GTK_ALIGN_END)
                gtk_label_set_wrap(label, 1)
                let click = gtk_gesture_click_new()
                connect(click, "released", unsafeBitCast(onReconnectNoteClicked as @convention(c)
                    (OpaquePointer?, Int32, Double, Double, gpointer?) -> Void, to: GCallback.self),
                    Unmanaged.passUnretained(self).toOpaque())
                gtk_widget_add_controller(W(label), click)
                gtk_overlay_add_overlay(rootWidget, W(label))
                reconnectNote = label
            }
            let readback = RemoteReconnectBook.shared.readback(pane: UUID(uuidString: paneToken))
            let text = "Reconnecting to \(entry.host) · \(readback?.failures ?? 0) failed probe(s)"
                + (readback?.reason.map { " · \($0)" } ?? "") + " · Press a key or click to retry"
            text.withCString { gtk_label_set_text(reconnectNote, $0) }
        } else if let reconnectNote {
            gtk_overlay_remove_overlay(rootWidget, W(reconnectNote))
            self.reconnectNote = nil
        }
    }
}

private let onReconnectNoteClicked: @MainActor @convention(c)
    (OpaquePointer?, Int32, Double, Double, gpointer?) -> Void = { _, _, _, _, data in
    MainActor.assumeIsolated {
        guard let data else { return }
        let surface = Unmanaged<GhosttySurface>.fromOpaque(data).takeUnretainedValue()
        surface.controller?.retryRemotePaneClicked(surface)
    }
}

extension AppController {
    func reconnectSession(_ target: String?, window: String?) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            if let pool = LinuxRemoteCatalogs.windows[windowID]?.pool, pool.paused {
                return err("the window's logins to \(pool.host) are paused after the SSH agent refused one: run window remote reconnect \(windowID)")
            }
            guard remoteClients[id]?.reconnect() == true else { return err("session has no stream to its origin to reconnect") }
            return ok(id)
        }
    }

    func reconnectRemoteWindow(window: String?) -> ControlResponse {
        guard let catalog = LinuxRemoteCatalogs.windows[windowID] else { return err("window.remote.reconnect requires a remote window") }
        if case .refused(let reason) = store.catalogState { return err(reason) }
        catalog.pool.resume()
        if catalog.mirror.state != .connected { catalog.connect() }
        for client in remoteClients.values { client.retryNow(); client.tick() }
        RemoteReconnectBook.shared.retryNow(sessions: Set(store.workspaces.flatMap(\.sessions).map(\.id)), now: Date())
        tickReconnects()
        return ok()
    }
}
