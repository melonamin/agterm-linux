import CGtk
import Foundation
import agtermCore

@MainActor
extension AppController {
    // MARK: - Row context menu

    @discardableResult
    func duplicateSession(_ id: UUID) -> Session? {
        noteUserActivity()
        if sendRemoteGUI(ControlRequest(cmd: .sessionDuplicate, target: id.uuidString)) { return nil }
        guard let duplicate = store.duplicateSession(id) else { return nil }
        reconcile()
        return duplicate
    }

    func showRowContextMenu(row clicked: OpaquePointer, x: Double, y: Double) {
        guard let sid = rowSession[clicked] else { return }
        noteUserActivity()
        if !store.sidebarSelectionIDs.contains(sid) {
            // This path bypasses `selectSession`, so it owes its end-search convention.
            endSearchForSelectionChange()
            store.openSession(sid, sidebarSelection: [sid])
            sidebarSelectionAnchor = sid
            syncSidebarSelection()
            // `focus: false`: a grab here re-enters the sidebar sync, which can free the row this function
            // parents the menu to below.
            showActive(focus: false)
            // Selecting cleared this row's unseen badge and auto-reset glyph; only a content sync takes
            // them off the row. Safe here: the menu is parented further down, so nothing can unroot it.
            syncSidebar()
        }
        // Re-resolved after the sync above: a structural op could have replaced the clicked widget, and
        // the menu is parented to it below.
        guard let row = sidebarRuntime.rows[sid]?.row else { return }
        // Tear down the previous popover before storing the replacement. Popping down a newly-created,
        // not-yet-mapped GtkPopover crashes inside gtk_popover_popdown. Read the capture BEFORE the
        // dismissal consumes it (see `popupPopover`).
        let heldSearchEntry = searchEntryCaptureSurvives(contextMenuPopover)
        dismissContextMenu(refocus: false)
        contextMenuSession = sid
        let targets = store.sidebarSelectionTargets(forContextSession: sid)
        let sessions = targets.compactMap { store.session(withID: $0) }
        let suffix = targets.count > 1 ? " \(targets.count) Sessions" : ""
        let menu = LinuxMenu()
        if sessions.count == 1, let session = sessions.first, session.remoteHost != nil {
            menu.section { section in
                section.item("Retry Connection") { [weak self] in
                    guard let self else { return }
                    dismissContextMenu()
                    if LinuxRemoteCatalogs.windows[windowID] != nil { _ = reconnectRemoteWindow(window: nil) } else {
                        _ = reconnectSession(session.id.uuidString, window: nil)
                    }
                }
            }
        }
        menu.section { appendSnoozeItems(to: $0, targets: targets) }
        menu.section { section in appendCompanionItems(to: section, targets: targets) }
        if targets.count == 1 {
            menu.section { section in
                section.item("Rename", shortcut: resolvedChord(for: .renameSession)) { [weak self] in self?.contextRename() }
                section.item("Copy Name") { [weak self] in self?.contextCopyName() }
                section.item("Duplicate Session",
                             shortcut: resolvedChord(for: .duplicateSession)) { [weak self] in self?.contextDuplicate() }
                section.item("Reveal in Files") { [weak self] in self?.contextRevealDirectory() }
            }
        }
        menu.section { section in
            section.item(sessions.allSatisfy(\.flagged) ? "Unflag\(suffix)" : "Flag\(suffix)",
                         shortcut: targets.count == 1 ? resolvedChord(for: .toggleFlag) : nil) { [weak self] in self?.contextFlag() }
            appendAttentionItems(to: section, targets: targets, sessions: sessions, suffix: suffix)
            appendTintMenu(to: section, sessionIDs: targets)
        }
        menu.section { section in
            if targets.count == 1 {
                section.item(store.workspace(forSession: sid)?.isRoot == true ? "Focus Top-Level Sessions" : "Focus Workspace") { [weak self] in self?.contextFocusWorkspace() }
            }
            let destinations = store.displayWorkspaces.filter { ws in
                targets.contains(where: { store.workspace(forSession: $0)?.id != ws.id })
                    || (targets.count == 1 && sessions.first?.parentID != nil)
            }
            section.submenu("Move to") { submenu in
                for ws in destinations {
                    submenu.item(ws.label) { [weak self] in self?.contextMoveToWorkspace(ws.id) }
                }
            }
        }
        menu.section { section in
            section.item(targets.count > 1 ? "Close \(targets.count) Sessions" : "Close Session",
                         shortcut: targets.count == 1 ? resolvedChord(for: .closeSession) : nil) { [weak self] in self?.contextCloseSession() }
            if sessions.contains(where: { AttachedOrigin($0) != nil }) {
                section.item("Terminate on Origin") { [weak self] in
                    guard let self else { return }
                    dismissContextMenu()
                    _ = sendRemoteGUI(ControlRequest(cmd: .sessionTerminate, target: sid.uuidString,
                        args: ControlArgs(targets: targets.map(\.uuidString), undoable: true)))
                }
            }
        }
        presentContextMenu(menu, on: row, x: x, y: y, keepingCapture: heldSearchEntry)
    }

    /// The one way a context menu reaches the screen: pointed at the click, below-right of it like
    /// a desktop menu, and registered in the shared slot so dismissal and deferred rebuilds see it.
    func presentContextMenu(_ menu: LinuxMenu, on parent: OpaquePointer, x: Double, y: Double,
                            keepingCapture heldSearchEntry: Bool) {
        let popover = menu.makePopover()
        attachControllerContext(to: popover, windowID: windowID)
        contextMenuPopover = popover
        connectContextMenuClosed(popover)
        gtk_widget_set_parent(W(popover), W(parent))
        var rect = GdkRectangle(x: Int32(x), y: Int32(y), width: 1, height: 1)
        gtk_popover_set_pointing_to(POPOVER(popover), &rect)
        gtk_popover_set_position(POPOVER(popover), GTK_POS_BOTTOM)
        gtk_widget_set_halign(W(popover), GTK_ALIGN_START)
        popupPopover(popover, keepingCapture: heldSearchEntry)
    }

    private func appendAttentionItems(to section: LinuxMenu, targets: [UUID], sessions: [Session], suffix: String) {
        if targets.contains(where: { store.session(withID: $0)?.agentIndicator.status == .idle }) {
            section.item("Mark for Attention") { [weak self] in
                guard let self else { return }
                dismissContextMenu()
                store.markForAttention(targets)
                syncSidebar()
            }
        }
        if sessions.contains(where: { $0.agentIndicator.status != .idle }) {
            section.item("Clear Status\(suffix)",
                         shortcut: targets.count == 1 ? resolvedChord(for: .clearStatus) : nil) { [weak self] in self?.contextClearStatus() }
        }
    }

    /// Every popover assigned to the shared `contextMenuPopover` slot must connect this, or GTK's own
    /// Escape / click-away dismissal goes unnoticed.
    private func connectContextMenuClosed(_ popover: OpaquePointer) {
        connect(popover, "closed", unsafeBitCast(onCtxClosed as @convention(c)
            (OpaquePointer?, gpointer?) -> Void, to: GCallback.self))
    }

    /// Whether a sidebar context menu is on screen right now. Visibility, not the bare handle: a missed
    /// `"closed"` emission may then let a deferred rebuild run, but can never make it defer forever.
    var contextMenuIsOpen: Bool {
        if closingContextMenuPopover != nil { return true }
        guard let popover = contextMenuPopover else { return false }
        return gtk_widget_get_visible(W(popover)) != 0
    }

    /// Programmatic dismissal: an item was activated, a new menu is opening, or the window is closing.
    /// Escape and click-away arrive at `contextMenuDidClose` instead.
    func dismissContextMenu(refocus: Bool = true) {
        finishClosingContextMenu()
        guard let popover = contextMenuPopover else { return }
        clearContextMenuState()
        detachPopover(popover, popdown: true, refocus: refocus)
    }

    /// GTK dismissed the menu itself: Escape, or a click away.
    func contextMenuDidClose(_ popover: OpaquePointer?) {
        guard let popover, popover == contextMenuPopover else { return }
        clearContextMenuState()
        // A menu row pops the menu down BEFORE it activates its action, which it resolves through the
        // popover's widget ancestry; unparenting here would orphan the row mid-click and drop the action.
        // Until the idle detaches it, `contextMenuIsOpen` holds rebuilds off and a dismissal detaches it now.
        finishClosingContextMenu()
        closingContextMenuPopover = popover
        _ = g_object_ref(RAW(popover))
        let address = Int(bitPattern: popover)
        runOnMain { MainActor.assumeIsolated {
            guard let popover = OpaquePointer(bitPattern: address) else { return }
            defer { g_object_unref(RAW(popover)) }
            guard gWindows[self.windowID] === self, self.closingContextMenuPopover == popover else { return }
            self.finishClosingContextMenu()
        } }
    }

    /// Detach a GTK-closed menu whose deferred detach has not run yet.
    private func finishClosingContextMenu() {
        guard let popover = closingContextMenuPopover else { return }
        closingContextMenuPopover = nil
        detachPopover(popover, popdown: false)
    }

    /// Always called BEFORE `detachPopover(popdown: true)`, so the `"closed"` that popdown emits
    /// synchronously early-returns instead of unparenting twice.
    private func clearContextMenuState() {
        contextMenuPopover = nil
    }

    func contextFocusWorkspace() {
        guard let id = contextMenuSession, let ws = store.workspace(forSession: id) else { return }
        dismissContextMenu()
        store.toggleFocusedWorkspace(ws.id)
        syncSidebar()
    }

    func contextMoveToWorkspace(_ ws: UUID) {
        guard let id = contextMenuSession else { return }
        let targets = store.sidebarSelectionTargets(forContextSession: id)
        dismissContextMenu()
        moveSessionsRespectingHost(targets, toWorkspace: ws)
        reconcile()
    }

    func contextFlag() {
        guard let id = contextMenuSession else { return }
        let targets = store.sidebarSelectionTargets(forContextSession: id)
        let allFlagged = targets.compactMap { store.session(withID: $0) }.allSatisfy(\.flagged)
        dismissContextMenu()
        setFlagsFromGUI(targets, on: !allFlagged)
        syncSidebar()
    }

    func contextRename() {
        guard let id = contextMenuSession else { return }
        dismissContextMenu()
        selectSession(id)
        startRenameActive()
    }

    func contextCopyName() {
        guard let id = contextMenuSession, let name = store.session(withID: id)?.displayName else { return }
        dismissContextMenu()
        name.withCString { gdk_clipboard_set_text(gtk_widget_get_clipboard(W(window)), $0) }
    }

    func contextDuplicate() {
        guard let id = contextMenuSession else { return }
        dismissContextMenu()
        _ = duplicateSession(id)
    }

    func contextRevealDirectory() {
        guard let id = contextMenuSession else { return }
        dismissContextMenu()
        if !revealSessionDirectory(id) { showToast("Session directory is no longer available") }
    }

    func showWorkspaceContextMenu(_ rowData: gpointer?, x: Double, y: Double) {
        guard let rowData, let wsID = workspaceDiscButtons[OpaquePointer(rowData)] else { return }
        let parent = OpaquePointer(rowData)
        // See showRowContextMenu: dismiss the old popover before registering the new one, capture first.
        let heldSearchEntry = searchEntryCaptureSurvives(contextMenuPopover)
        dismissContextMenu(refocus: false)
        contextMenuWorkspace = wsID
        let expanded = isWorkspaceEffectivelyExpanded(wsID)
        let allFlagged = store.workspaces.first { $0.id == wsID }?.sessions.allSatisfy(\.flagged) == true
        let menu = LinuxMenu()
        menu.section { section in
            section.item(store.isSoleFocus(wsID) ? "Unfocus" : "Focus") { [weak self] in
                self?.contextWorkspaceFocus()
            }
            section.item(store.focusedWorkspaceIDs.contains(wsID) ? "Remove from Focus" : "Add to Focus") { [weak self] in self?.contextWorkspaceFocusMembership() }
            section.item(expanded ? "Collapse Workspace" : "Expand Workspace") { [weak self] in
                self?.dismissContextMenu()
                _ = self?.setWorkspaceExpansion(wsID.uuidString, window: nil, expanded: !expanded)
            }
        }
        menu.section { section in
            section.item(allFlagged ? "Unflag All Sessions" : "Flag All Sessions") { [weak self] in
                guard let self else { return }
                self.dismissContextMenu()
                if self.sendRemoteGUI(ControlRequest(cmd: .workspaceFlag, target: wsID.uuidString,
                                                     args: ControlArgs(mode: allFlagged ? "off" : "on"))) { return }
                _ = self.setWorkspaceFlag(wsID.uuidString, window: nil, mode: allFlagged ? .off : .on)
            }
            appendTintMenu(to: section, workspaceID: wsID)
        }
        menu.section { section in
            section.item("Rename", shortcut: resolvedChord(for: .renameWorkspace)) { [weak self] in
                self?.contextWorkspaceRename()
            }
            section.item("Copy Name") { [weak self] in self?.contextWorkspaceCopyName() }
        }
        if store.canRemoveWorkspace {
            menu.section { section in
                section.item("Delete Workspace") { [weak self] in self?.contextWorkspaceDelete() }
            }
        }
        presentContextMenu(menu, on: parent, x: x, y: y, keepingCapture: heldSearchEntry)
    }

    func contextWorkspaceRename() {
        guard let id = contextMenuWorkspace else { return }
        dismissContextMenu()
        beginRename(id: id, isWorkspace: true)
    }

    func contextWorkspaceCopyName() {
        guard let id = contextMenuWorkspace else { return }
        dismissContextMenu()
        guard let name = store.workspaceName(id) else { return }
        name.withCString { gdk_clipboard_set_text(gtk_widget_get_clipboard(W(window)), $0) }
    }

    func contextWorkspaceFocus() {
        guard let id = contextMenuWorkspace else { return }
        dismissContextMenu()
        store.toggleFocusedWorkspace(id)
        syncSidebar()
    }

    func contextWorkspaceFocusMembership() {
        guard let id = contextMenuWorkspace else { return }
        dismissContextMenu()
        store.setFocusMembership(id, member: !store.focusedWorkspaceIDs.contains(id))
        syncSidebar()
    }

    func contextWorkspaceDelete() {
        guard let id = contextMenuWorkspace, store.canRemoveWorkspace else { return }
        dismissContextMenu()
        pendingDeleteWorkspace = id
        let ws = store.workspaces.first(where: { $0.id == id })
        let heading = "Delete Workspace?"
        let body = DeletePrompt.workspaceMessage(name: ws?.name ?? "this workspace", sessions: ws?.sessions.count ?? 0)
        let dialog = OpaquePointer(heading.withCString { h in body.withCString { b in adw_alert_dialog_new(h, b) } })
        attachControllerContext(to: dialog, windowID: windowID)
        "cancel".withCString { i in "Cancel".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "delete".withCString { i in "Delete".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "delete".withCString { adw_alert_dialog_set_response_appearance(cast(dialog), $0, ADW_RESPONSE_DESTRUCTIVE) }
        "cancel".withCString { adw_alert_dialog_set_close_response(cast(dialog), $0) }
        connect(dialog, "response", unsafeBitCast(onDeleteWorkspaceResponse as @convention(c) (OpaquePointer?, UnsafePointer<CChar>?, gpointer?) -> Void, to: GCallback.self))
        adw_dialog_present(cast(dialog), W(window))
    }

    func confirmWorkspaceDelete(_ response: String) {
        defer { pendingDeleteWorkspace = nil }
        guard response == "delete", let id = pendingDeleteWorkspace, store.canRemoveWorkspace else { return }
        removeWorkspaceRespectingHost(id)
        reconcile()
    }

    func confirmDeleteWindow(_ id: UUID) {
        guard gLibrary.canRemoveWindow else { return }
        pendingDeleteWindow = id
        let name = gLibrary.windows.first(where: { $0.id == id })?.name ?? "this window"
        let dialog = OpaquePointer("Delete Window?".withCString { h in DeletePrompt.windowMessage(name: name).withCString { b in adw_alert_dialog_new(h, b) } })
        attachControllerContext(to: dialog, windowID: windowID)
        "cancel".withCString { i in "Cancel".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "delete".withCString { i in "Delete".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "delete".withCString { adw_alert_dialog_set_response_appearance(cast(dialog), $0, ADW_RESPONSE_DESTRUCTIVE) }
        "cancel".withCString { adw_alert_dialog_set_close_response(cast(dialog), $0) }
        connect(dialog, "response", unsafeBitCast(onDeleteWindowResponse as @convention(c) (OpaquePointer?, UnsafePointer<CChar>?, gpointer?) -> Void, to: GCallback.self))
        adw_dialog_present(cast(dialog), W(window))
    }

    func confirmWindowDelete(_ response: String) {
        defer { pendingDeleteWindow = nil }
        guard response == "delete", let id = pendingDeleteWindow, gLibrary.canRemoveWindow else { return }
        if let ctl = gWindows[id] {
            ctl.confirmedClose = true
            gtk_window_close(WIN(ctl.windowPointer))
        }
        gLibrary.removeWindow(id)
    }

    func renameWindowDialog(_ id: UUID) {
        pendingRenameWindow = id
        let cur = gLibrary.windows.first(where: { $0.id == id })?.name ?? ""
        let dialog = OpaquePointer("Rename Window".withCString { adw_alert_dialog_new($0, nil) })
        attachControllerContext(to: dialog, windowID: windowID)
        let entry = OpaquePointer(gtk_entry_new())
        cur.withCString { gtk_editable_set_text(entry, $0) }
        pendingRenameEntry = entry
        adw_alert_dialog_set_extra_child(cast(dialog), W(entry))
        "cancel".withCString { i in "Cancel".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "rename".withCString { i in "Rename".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "rename".withCString { adw_alert_dialog_set_response_appearance(cast(dialog), $0, ADW_RESPONSE_SUGGESTED) }
        "rename".withCString { adw_alert_dialog_set_default_response(cast(dialog), $0) }
        "cancel".withCString { adw_alert_dialog_set_close_response(cast(dialog), $0) }
        connect(dialog, "response", unsafeBitCast(onRenameWindowResponse as @convention(c) (OpaquePointer?, UnsafePointer<CChar>?, gpointer?) -> Void, to: GCallback.self))
        adw_dialog_present(cast(dialog), W(window))
    }

    func confirmWindowRename(_ response: String) {
        defer { pendingRenameWindow = nil; pendingRenameEntry = nil }
        guard response == "rename", let id = pendingRenameWindow, let entry = pendingRenameEntry,
              let cstr = gtk_editable_get_text(entry) else { return }
        let name = String(cString: cstr).trimmingCharacters(in: .whitespaces)
        guard !name.isEmpty else { return }
        gLibrary.renameWindow(id, to: name)
        if id == windowID { updateTitle() }
    }

    func contextClearStatus() {
        guard let id = contextMenuSession else { return }
        let targets = store.sidebarSelectionTargets(forContextSession: id)
        dismissContextMenu()
        for target in targets { store.clearStatus(target) }
        syncSidebar()
    }

    func contextCloseSession() {
        guard let id = contextMenuSession else { return }
        let targets = store.sidebarSelectionTargets(forContextSession: id)
        dismissContextMenu()
        guard targets.count > 1 else {
            requestCloseSession(id, closingCoversFirst: false)
            return
        }
        if sendRemoteGUI(ControlRequest(cmd: .sessionClose, target: targets.first?.uuidString,
                                       args: ControlArgs(targets: targets.map(\.uuidString), undoable: true))) { return }
        if linuxSettingsStore().load().closeGraceUndoEnabled ?? true {
            if store.softCloseSessions(targets) { reconcileSoftClose() }
        } else {
            for target in targets { store.closeSession(target) }
            reconcile()
        }
    }
}
