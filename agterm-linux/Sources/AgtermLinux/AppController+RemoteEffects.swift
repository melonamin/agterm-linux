import CGtk
import Foundation
import agtermCore

@MainActor
extension AppController {
    func remoteEffects(for id: UUID) -> RemotePresentationEffects {
        RemotePresentationEffects(
            status: { [weak self] status in
                self?.store.applyRemoteStatus(status, forSession: id)
                self?.reconcile(focusActive: false)
            },
            snapshotStatus: { [weak self] status in
                self?.store.applyRemoteSnapshotStatus(status, forSession: id)
                self?.reconcile(focusActive: false)
            },
            hud: { [weak self] hud in self?.showRemoteHud(hud, forSession: id) },
            notify: { [weak self] notify in
                self?.showRemoteNotification(notify, forSession: id)
            },
            connection: { [weak self] connection in
                guard let self else { return }
                LinuxCompanionFollower.shared.disconnected(connection, row: id)
                if connection != .connected { remoteOpeners.renew(id) }
                let previous = store.session(withID: id)?.remotePresentation?.connection
                store.setRemoteStreamPaused(connection.pausesStream, forSession: id)
                store.setRemoteConnection(connection, forSession: id)
                if connection != .connected { store.session(withID: id)?.syncLeadDeviceLabels() }
                if Self.remoteConnectionNeedsReconcile(from: previous, to: connection) {
                    reconcile(focusActive: false)
                } else {
                    syncSidebar()
                    updateTitle()
                }
            },
            context: { [weak self] context in
                self?.store.applyRemoteContext(context, forSession: id)
                self?.reconcile(focusActive: false)
            },
            name: { [weak self] name in
                self?.store.applyRemoteName(name, forSession: id)
                self?.reconcile(focusActive: false)
            },
            info: { [weak self] info in
                self?.store.applyRemoteInfo(info, forSession: id)
                self?.syncSidebar()
            },
            mode: { [weak self] mode in
                self?.store.setRemoteMode(mode, forSession: id)
                self?.syncSidebar()
            },
            askRequest: { [weak self] ask in self?.showReplicaAsk(ask, forSession: id) ?? false },
            askDismiss: { [weak self] ref in
                self?.store.dismissReplicaAsk(ref, forSession: id)
                self?.reconcile(focusActive: false)
            },
            pickRequest: { [weak self] in self?.showReplicaPick($0, forSession: id) ?? false },
            pickDismiss: { ref in SessionPickBook.shared.dismissReplica(ref, session: id) },
            overlayRequest: { [weak self] overlay in
                self?.showReplicaOverlay(overlay, forSession: id) ?? false
            },
            overlayClose: { [weak self] change in
                self?.store.closeReplicaOverlay(change.job, forSession: id)
                self?.reconcile(focusActive: false)
            },
            overlayResize: { [weak self] change in
                self?.store.resizeReplicaOverlay(change, forSession: id)
                self?.reconcile(focusActive: false)
            },
            sound: { [weak self] sound in
                guard let store = self?.store, let row = store.session(withID: id), !store.snoozeHoldsDelivery(row),
                      let name = sound.name ?? linuxSettingsStore().load().blockedStatusSoundName, !name.isEmpty else { return }
                StatusSoundPlayer.shared.play(name)
            },
            layout: { [weak self] layout in self?.applyRemoteLayout(layout, forSession: id) },
            pageRequest: { [weak self] page in
                guard let self else { return "session closed" }
                return self.showReplicaPage(page, forSession: id)
            },
            pageClose: { [weak self] change in
                self?.store.closeReplicaPage(change.page, forSession: id)
                self?.reconcile(focusActive: false)
            },
            pageCommand: { [weak self] command in self?.applyReplicaPageCommand(command, forSession: id) },
            respawns: { [weak self] counts, seed in self?.applyRemoteRespawns(counts, seed: seed, forSession: id) },
            linkRefused: { [weak self] reason in
                let host = self?.store.session(withID: id)?.remoteHost ?? "origin"
                NotificationManager.send(title: "Open remote file", body: reason.message(host: host))
            },
            linkClickRefused: { [weak self] in self?.remoteOpeners.finish($0) },
            linkSnapshot: { [weak self] snapshot in
                guard let self else { return }
                remoteOpeners.receive(snapshot, session: id, controller: self)
            },
            message: { [weak self] in self?.store.emitRemoteMessage($0, forSession: id) },
            mail: { [weak self] in self?.store.applyRemoteMail($0, forSession: id) },
            companions: { [weak self] list in
                LinuxCompanionFollower.shared.receive(list, row: id)
                self?.reconcile(focusActive: false)
            },
            progress: { [weak self] report in
                guard GhosttyApp.shared.progressStyle else { return }
                self?.store.applyRemoteProgress(report, forSession: id)
            },
            jobProgress: { [weak self] report in
                guard GhosttyApp.shared.progressStyle else { return }
                self?.store.applyRemoteJobProgress(report, forSession: id)
            },
            leadDevices: { [weak self] devices in
                self?.store.applyRemoteLeadDevices(devices, forSession: id)
                self?.store.session(withID: id)?.syncLeadDeviceLabels()
            },
            leads: { [weak self] in
                guard let self, let session = store.session(withID: id) else { return [] }
                return store.originLeads(of: session)
            },
            viewed: { [weak self] in
                guard let self, let row = store.session(withID: id), LinuxDesktopActivity.shared.inUse else { return [] }
                let panes = [row.surface, row.splitSurface].compactMap { surface -> UUID? in
                    guard let surface = surface as? GhosttySurface, gtk_widget_get_mapped(W(surface.glArea)) != 0,
                          coveredPaneRefusal(surface) == nil else { return nil }
                    return UUID(uuidString: surface.paneToken)
                }
                return store.originPanes(panes, of: row)
            },
            inUse: { LinuxDesktopActivity.shared.inUse },
            ended: { [weak self] in
                guard let self else { return }
                LinuxCompanionFollower.shared.forget(id)
                for local in store.remoteSessionEnded(forSession: id) { closeRemovedRemotePane(local, forSession: id) }
                reconcile(focusActive: false)
            },
            renamed: { [weak self] name in
                self?.store.applyAcceptedRename(name, forSession: id)
                self?.rebuildAfterRename()
            },
            warn: { reason in
                LinuxStructuredLogger(category: "RemotePresentation")
                    .notice("presentation stream for \(id): \(reason)")
            })
    }

    /// Leaving `connected` releases a replica ask and orphans replica overlays, which only a reconcile takes
    /// off screen. No other move may reconcile: `.connecting` is reported from inside `reconcile`'s own
    /// `syncRemotePresentations`.
    nonisolated static func remoteConnectionNeedsReconcile(from previous: RemotePresentationConnection?,
                                                           to next: RemotePresentationConnection) -> Bool {
        previous == .connected && next != .connected
    }

    func showRemoteNotification(_ notify: PresentationNotify, forSession id: UUID) {
        guard store.session(withID: id) != nil else { return }
        let title = store.recordNotificationEvent(forSession: id, title: notify.title,
                                                  body: notify.body, origin: .mirrored) ?? notify.title
        _ = store.recordTerminalNotification(TerminalNotificationRecord(
            sessionID: id, windowID: windowID, pane: .main, title: title, body: notify.body,
            firingIsFocused: false, appActive: false))
        syncSidebar()
        NotificationManager.send(title: title, body: notify.body,
                                 target: TerminalNotification.identity(windowID: windowID,
                                                                       sessionID: id, pane: .main))
    }

    func showRemoteHud(_ hud: PresentationHud?, forSession id: UUID) {
        guard let session = store.session(withID: id), session.remotePresentation != nil else { return }
        guard let hud, hud.remaining != 0 else {
            if store.closeBridgedHud(forSession: id) { reconcile(focusActive: false) }
            return
        }
        let spec = HudSpec(message: hud.spec.message, detail: hud.spec.detail, spinner: hud.spec.spinner,
                           backgroundColor: hud.spec.backgroundColor, textColor: hud.spec.textColor,
                           sizePercent: hud.spec.sizePercent, position: hud.spec.position,
                           hideAfter: hud.remaining, markdown: hud.spec.markdown, fontSize: hud.spec.fontSize,
                           sticky: hud.spec.sticky, frame: hud.spec.frame)
        let pane = store.localPane(hud.pane, in: session).flatMap { session.rendersPane($0) ? $0 : nil }
        let placement = ControlHudPlacement(pane: pane)
        let bridged = session.hudActive && session.remotePresentation?.hudBridged == true
        guard bridged || !session.hudActive else { return }
        let response = bridged
            ? updateHud(id.uuidString, window: nil, spec: spec, placement: placement)
            : openHud(id.uuidString, window: nil, spec: spec, placement: placement)
        if response.ok { store.markHudBridged(forSession: id) }
    }

    func applyRemoteLayout(_ layout: PresentationLayout, forSession id: UUID) {
        let before = store.session(withID: id)?.paneIdentity
        let removed = store.applyRemoteLayout(layout, forSession: id, attach: LinuxRemoteAttachLines())
        if let session = store.session(withID: id), before != session.paneIdentity,
           let primary = session.surface as? GhosttySurface,
           let split = session.splitSurface as? GhosttySurface {
            syncSwappedPaneAdapters(id, primary: primary, split: split)
        }
        for local in removed { closeRemovedRemotePane(local, forSession: id) }
        reconcile(focusActive: false)
    }

    func closeRemovedRemotePane(_ local: UUID, forSession id: UUID) {
        guard store.canCloseRemovedRemotePane(local, forSession: id),
              let session = store.session(withID: id) else { return }
        defer { store.attachOriginAdditions(forSession: id, attach: LinuxRemoteAttachLines()) }
        let split = session.splitPaneIdentity == local
        let surface = (split ? session.splitSurface : session.surface) as? GhosttySurface
        if split, surface == nil { store.closeSplit(id); return }
        let ended = session.remotePresentation?.originEnded == true
        if ended, surface == nil { _ = store.closePrimaryPane(id); return }
        let survivor = split ? session.surface : session.splitSurface
        // GTK creates adapters for background panes before they spawn. There is no child-exit
        // callback to await from an unspawned adapter, so a confirmed removal can release it now.
        let unspawned = surface?.isRealized != true && (split || ended)
        guard survivor?.isRealized == true || store.remotePaneIsHeld(local, forSession: id) || unspawned,
              surface?.claimProcessExit() == true else { return }
        if split {
            closeSplitPane(id, alreadyFinalized: local)
        } else {
            closePrimaryPane(id, alreadyFinalized: local)
        }
    }
}
