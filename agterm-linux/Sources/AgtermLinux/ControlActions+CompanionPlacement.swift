import Foundation
import agtermCore

@MainActor
extension AppController {
    func closeSessionChecked(_ target: UUID, window: UUID, expectCompanions: Set<UUID>) -> Result<CheckedSessionClose, CheckedSessionClose.Refusal> {
        guard let info = library.windows.first(where: { $0.id == window }) else { return .failure(.windowNotFound(window)) }
        guard let store = library.store(for: window) else { return .failure(.windowNotOpen) }
        guard !info.isRemote else { return .failure(.remoteSession) }
        let result = store.closeSessionChecked(target, expectCompanions: expectCompanions)
        if case .success = result { gWindows[window]?.reconcile() }
        return result
    }

    func convertToCompanion(_ target: String?, window: String?) -> ControlResponse {
        convertCompanion(target, recordsHistory: false)
    }

    func convertCompanion(_ target: String?, recordsHistory: Bool) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            switch store.convertToCompanion(id, recordsHistory: recordsHistory) {
            case .failure(let failure): return err(failure.message)
            case .success(let parent):
                reconcile()
                return ControlResponse(ok: true, result: ControlResult(id: id.uuidString, parent: parent.id.uuidString))
            }
        }
    }

    func moveLinuxCompanion(_ target: String?, parent: String, index: Int?) -> ControlResponse {
        let id: UUID
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let value): id = value
        }
        switch resolveSessionResponse(parent) {
        case .failure(let response): return response
        case .success(let parentID):
            switch store.moveCompanion(id, under: parentID, at: index) {
            case .failure(let failure): return err(failure.message)
            case .success:
                reconcile(focusActive: false)
                return ControlResponse(ok: true, result: ControlResult(id: id.uuidString, parent: parentID.uuidString))
            }
        }
    }

    func createLinuxPageSession(_ target: String?, options: ControlSessionOverlayOpenOptions) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            guard let source = options.page else { return err(OverlayHtmlError.pageSessionNeedsPage) }
            if options.persistent, let failure = LinuxBrowserStore.shared.failure() { return err(failure) }
            let overlay = HtmlOverlay(pageRow: source, options: options)
            switch store.addPageSession(after: id, overlay: overlay, select: options.follow, backgroundColor: options.backgroundColor) {
            case .failure: return err("could not create page session")
            case .success(let row):
                _ = LinuxHtmlOverlayRegistry.shared.page(for: overlay, controller: self, backgroundColor: options.backgroundColor)
                reconcile(focusActive: options.follow)
                return ControlResponse(ok: true, result: ControlResult(id: row.id.uuidString, pageID: overlay.id.uuidString))
            }
        }
    }

    func moveCompanion(_ target: String?, parent: String, index: Int?, window: String?) async -> ControlResponse {
        moveLinuxCompanion(target, parent: parent, index: index)
    }

    func resolveCompanionPromotion(_ placement: ControlCompanionPromotion) -> ResolveResponse<CompanionPromotion> {
        switch placement {
        case .afterOwnGroup: return .success(.afterOwnGroup)
        case .workspace(let target):
            switch resolveWorkspaceResponse(target) {
            case .failure(let response): return .failure(response)
            case .success(let id): return .success(.workspace(id, slot: nil))
            }
        case .beside(let target, let after):
            switch resolveSessionResponse(target) {
            case .failure(let response): return .failure(response)
            case .success(let id): return .success(.beside(id, after: after))
            }
        }
    }

    func promoteLinuxCompanion(_ target: String?, placement: ControlCompanionPromotion) -> ControlResponse {
        let id: UUID
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let resolved): id = resolved
        }
        switch resolveCompanionPromotion(placement) {
        case .failure(let response): return response
        case .success(let promotion):
            switch store.promoteCompanion(id, to: promotion) {
            case .failure(let refusal): return err(refusal.message)
            case .success:
                reconcile(focusActive: false)
                return ok(id)
            }
        }
    }

    func promoteCompanion(_ target: String?, placement: ControlCompanionPromotion, window: String?) async -> ControlResponse {
        promoteLinuxCompanion(target, placement: placement)
    }

    func createPageSession(_ target: String?, window: String?, options: ControlSessionOverlayOpenOptions) async -> ControlResponse {
        createLinuxPageSession(target, options: options)
    }
}
