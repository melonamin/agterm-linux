import Foundation
import agtermCore

@MainActor
extension AppController {
    func setFlagsFromGUI(_ ids: [UUID], on: Bool) {
        if sendRemoteGUI(ControlRequest(cmd: .sessionFlag, args: ControlArgs(targets: ids.map(\.uuidString), mode: on ? "on" : "off"))) { return }
        store.setFlag(on, forSessions: ids)
    }

    func setTintFromGUI(_ tint: SidebarTint?, id: UUID, workspace: Bool = false) {
        let request = ControlRequest(cmd: workspace ? .workspaceTint : .sessionTint, target: id.uuidString,
            args: ControlArgs(mode: tint == nil ? "clear" : "set", tint: tint?.color.rawValue, tintOn: tint?.parts.map(\.rawValue)))
        if sendRemoteGUI(request) { return }
        if workspace { store.setTint(tint, forWorkspace: id) } else { store.setTint(tint, forSession: id) }
    }

    func createSessionFromGUI(in workspace: UUID) {
        if sendRemoteGUI(ControlRequest(cmd: .sessionNew, args: ControlArgs(workspace: workspace.uuidString))) { return }
        _ = store.addSession(toWorkspace: workspace, cwd: newSessionCwd(in: workspace), at: newSessionIndex(in: workspace))
    }

    func createWorkspaceFromGUI() {
        if sendRemoteGUI(ControlRequest(cmd: .workspaceNew, args: ControlArgs(name: store.defaultWorkspaceName))) { return }
        _ = store.addSession(toWorkspace: store.addWorkspace(name: store.defaultWorkspaceName).id, cwd: Self.homeCwd)
    }

    func renameRowFromGUI(_ id: UUID, isWorkspace: Bool, to name: String) {
        if sendRemoteGUI(ControlRequest(cmd: isWorkspace ? .workspaceRename : .sessionRename,
                                       target: id.uuidString, args: ControlArgs(name: name))) { return }
        if isWorkspace { return store.renameWorkspace(id, to: name) }
        store.renameSession(id, to: name, origin: remoteClients[id]) { [weak self] reason in
            if let reason { NotificationManager.send(title: "Rename Session", body: reason) }
            // Local completion can run inside GTK focus-leave. The caller defers that rebuild.
            if self?.remoteClients[id] != nil {
                MainTimer.schedule(after: 0) { [weak self] in self?.rebuildAfterRename() }
            }
        }
    }

    func toggleSplitRespectingHost(_ id: UUID, axis: SplitAxis?) {
        if sendRemoteGUI(ControlRequest(cmd: .sessionSplit, target: id.uuidString,
                                       args: ControlArgs(mode: "toggle", axis: axis?.rawValue))) { return }
        store.toggleSplit(id, axis: axis)
    }

    func toggleScratchRespectingHost(_ id: UUID) {
        if sendRemoteGUI(ControlRequest(cmd: .sessionScratch, target: id.uuidString, args: ControlArgs(mode: "toggle"))) { return }
        store.toggleScratch(id)
    }

    func removeWorkspaceRespectingHost(_ id: UUID) {
        if sendRemoteGUI(ControlRequest(cmd: .workspaceDelete, target: id.uuidString)) { return }
        store.removeWorkspace(id)
    }

    func moveSessionRespectingHost(_ id: UUID, toWorkspace workspace: UUID) {
        _ = moveSessionsRespectingHost([id], toWorkspace: workspace)
    }

    @discardableResult
    func moveSessionsRespectingHost(_ ids: [UUID], toWorkspace workspace: UUID, at index: Int? = nil) -> Int {
        let target = store.workspaces.first(where: { $0.id == workspace })?.sessions[safe: index ?? -1]?.id
        if ids.count == 1, let id = ids.first, store.session(withID: id)?.parentID != nil {
            return promoteCompanionRespectingHost(id, placement: target.map { .beside($0.uuidString, after: false) }
                ?? .workspace(workspace.uuidString)) ? 1 : 0
        }
        let args = target.map { ControlArgs(targets: ids.map(\.uuidString), before: $0.uuidString) }
            ?? ControlArgs(targets: ids.map(\.uuidString), workspace: workspace.uuidString)
        if sendRemoteGUI(ControlRequest(cmd: .sessionMove, target: ids.first?.uuidString, args: args)) { return 0 }
        return store.moveSessions(ids, toWorkspace: workspace, at: index)
    }

    @discardableResult
    func promoteCompanionRespectingHost(_ id: UUID, placement: ControlCompanionPromotion) -> Bool {
        let args: ControlArgs
        switch placement {
        case .afterOwnGroup: args = ControlArgs()
        case .workspace(let target): args = ControlArgs(workspace: target)
        case .beside(let anchor, let after): args = after ? ControlArgs(after: anchor) : ControlArgs(before: anchor)
        }
        if sendRemoteGUI(ControlRequest(cmd: .sessionCompanionPromote, target: id.uuidString, args: args)) { return true }
        return promoteLinuxCompanion(id.uuidString, placement: placement).ok
    }

    func reorderSessionRespectingHost(_ id: UUID, _ direction: ReorderDirection) {
        if sendRemoteGUI(ControlRequest(cmd: .sessionMove, target: id.uuidString, args: ControlArgs(to: direction.rawValue))) { return }
        store.reorderSession(id, direction)
    }

    func reorderWorkspaceRespectingHost(_ id: UUID, _ direction: ReorderDirection) {
        if sendRemoteGUI(ControlRequest(cmd: .workspaceMove, target: id.uuidString, args: ControlArgs(to: direction.rawValue))) { return }
        store.reorderWorkspace(id, direction)
    }

    func newSessionCwd(in workspace: UUID) -> String {
        Self.newSessionCwd(settings: linuxSettingsStore().load(), activeSession: store.newSessionDirectorySource(inWorkspace: workspace))
    }
}

private extension Array {
    subscript(safe index: Int) -> Element? { indices.contains(index) ? self[index] : nil }
}

extension ControlServer {
    /// The socket worker waits for the presentation reply while GTK drains frames and the client timeout.
    func renameOnOrigin(_ request: ControlRequest) -> ControlResponse? {
        guard let name = request.args?.name else { return nil }
        let box = LinuxRemoteCompanionBox()
        let ready = DispatchSemaphore(value: 0)
        runOnMain {
            MainActor.assumeIsolated {
                guard case .controller(let controller?) = Self.route(for: request) else {
                    box.response = Self.route(for: request).response(for: request)
                    ready.signal()
                    return
                }
                switch controller.resolveSessionResponse(request.target) {
                case .failure(let response):
                    box.response = response
                    ready.signal()
                case .success(let id):
                    controller.store.renameSession(id, to: name, origin: controller.remoteClients[id]) { reason in
                        if gWindows[controller.windowID] === controller { controller.rebuildAfterRename() }
                        box.response = reason.map(controller.err) ?? controller.ok(id)
                        ready.signal()
                    }
                }
            }
        }
        ready.wait()
        return box.response
    }
}
