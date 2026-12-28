import Foundation
import agtermCore

@MainActor
extension AppController {
    /// Resolve group changes before ordinary sibling reordering.
    func handleCompanionDrop(_ ids: [UUID], onto target: UUID, y: Double, targetHeight: Double) -> Bool {
        if ids.count > 1 { return handleGroupDrop(ids, onto: target, y: y, height: targetHeight) }
        guard store.sidebarMode == .tree, ids.count == 1, let id = ids.first,
              let source = store.session(withID: id),
              let destination = store.session(withID: target) else { return false }
        let middle = y > targetHeight / 3 && y < targetHeight * 2 / 3
        if source.parentID == nil {
            guard destination.parentID == nil, middle else { return false }
            guard case .success = store.canMoveCompanion(id, under: target) else { return true }
            var args = ControlArgs()
            args.parent = target.uuidString
            args.index = 0
            if sendRemoteGUI(ControlRequest(cmd: .sessionCompanionMove, target: id.uuidString, args: args)) { return true }
            _ = moveLinuxCompanion(id.uuidString, parent: target.uuidString, index: 0)
            return true
        }
        guard let parent = source.parentID else { return false }
        if destination.parentID == nil, !middle {
            _ = promoteCompanionRespectingHost(id, placement: .beside(target.uuidString, after: y >= targetHeight / 2))
            return true
        }
        let row: SidebarDrop.CompanionDropRow
        let index: Int
        if let targetParent = destination.parentID {
            guard let position = store.companions(of: targetParent).firstIndex(where: { $0.id == target }) else { return false }
            row = .parent(targetParent)
            index = LinuxSidebarPolicy.dropInsertionSlot(targetIndex: position, y: y, height: targetHeight)
        } else {
            row = .parent(target)
            index = SidebarDrop.onItemIndex
        }
        guard let move = SidebarDrop.companionReparent(from: parent, onto: row, childIndex: index),
              case .success = store.canMoveCompanion(id, under: move.parent) else { return false }
        var args = ControlArgs()
        args.parent = move.parent.uuidString
        args.index = move.slot
        if sendRemoteGUI(ControlRequest(cmd: .sessionCompanionMove, target: id.uuidString, args: args)) { return true }
        _ = moveLinuxCompanion(id.uuidString, parent: move.parent.uuidString, index: move.slot)
        return true
    }
}

extension AppController {
    private func handleGroupDrop(_ ids: [UUID], onto target: UUID, y: Double, height: Double) -> Bool {
        guard store.sidebarMode == .tree, let row = store.session(withID: target), row.parentID == nil,
              let workspace = store.workspace(forSession: target) else { return false }
        let companions = ids.filter { store.session(withID: $0)?.parentID != nil }
        guard companions.isEmpty || companions.count == ids.count else { return true }
        if y > height / 3 && y < height * 2 / 3 {
            for id in ids {
                guard case .success = store.canMoveCompanion(id, under: target) else { return true }
            }
            if needsOrigin(ids) {
                let steps = store.isRemoteWindow ? ids.reversed().map { ($0, 0) } : Array(zip(ids, store.nestSlots(ids)))
                performGroupSteps(steps.map { id, slot in
                    var args = ControlArgs(window: windowID.uuidString)
                    args.parent = target.uuidString
                    args.index = slot
                    return ControlRequest(cmd: .sessionCompanionMove, target: id.uuidString, args: args)
                }[...])
            } else if case .success = store.moveCompanions(ids, under: target) { reconcile() }
            return true
        }
        guard !companions.isEmpty else { return false }
        let roots = workspace.sessions.filter { $0.parentID == nil }
        guard let index = roots.firstIndex(where: { $0.id == target }) else { return true }
        let slot = index + (y >= height / 2 ? 1 : 0)
        promoteGroup(ids, workspace: workspace.id, before: slot < roots.count ? roots[slot].id : nil)
        return true
    }

    func promoteGroup(_ ids: [UUID], workspace: UUID, before anchor: UUID?) {
        let roots = store.workspaces.first { $0.id == workspace }?.sessions.filter { $0.parentID == nil } ?? []
        let slot = anchor.flatMap { id in roots.firstIndex { $0.id == id } }
        if needsOrigin(ids) {
            let placement = store.promotionAnchor(inWorkspace: workspace, slot: slot)
            for id in ids {
                guard case .success = store.canPromoteCompanion(id, to: placement) else { return }
            }
            performGroupSteps(ids.map { id in
                var args = ControlArgs(window: windowID.uuidString)
                if let anchor { args.before = anchor.uuidString } else { args.workspace = workspace.uuidString }
                return ControlRequest(cmd: .sessionCompanionPromote, target: id.uuidString, args: args)
            }[...])
        } else if case .success = store.promoteCompanions(ids, inWorkspace: workspace, slot: slot) { reconcile() }
    }

    private func needsOrigin(_ ids: [UUID]) -> Bool {
        store.isRemoteWindow || ids.contains { store.session(withID: $0)?.remoteHost != nil }
    }

    private func performGroupSteps(_ requests: ArraySlice<ControlRequest>) {
        guard let first = requests.first else { return }
        remoteAttachRequest(first) { [weak self] reply in
            guard reply.ok else { return self?.showToast(reply.error ?? "Could not move session") ?? () }
            self?.performGroupSteps(requests.dropFirst())
        }
    }
}
