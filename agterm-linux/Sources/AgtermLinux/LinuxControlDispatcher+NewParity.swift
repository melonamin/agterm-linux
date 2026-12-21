import Foundation
import agtermCore

@MainActor
extension LinuxControlDispatcher {
    func dispatchNewParityCommand(_ request: ControlRequest) -> ControlResponse? {
        switch request.cmd {
        case .sessionUndo:
            guard let target = request.target, let id = UUID(uuidString: target) else {
                return actions.err("session.undo requires --target with the undo id a close answered")
            }
            guard actions.store.undoPendingClose(id, recordsHistory: false) else { return actions.err(AppStore.closeNoLongerUndoable) }
            actions.reconcile()
            return actions.ok(id)
        case .sessionOverlayFollow, .sessionOverlaySearch, .sessionOverlayChanges, .sessionOverlayFiles, .sessionOverlayWrap, .sessionOverlayExpand: return dispatchTextPage(request)
        case .sessionOverlayOpen, .sessionOverlayClose, .sessionOverlayResize, .sessionOverlayResult,
             .sessionOverlayReload, .sessionOverlayNavigate, .sessionOverlaySubmit, .sessionOverlayCopy,
             .sessionOverlayText, .sessionOverlayHide, .sessionOverlayShow, .sessionOverlayToggle:
            return dispatchV039OverlayCommand(request)
        case .sessionTint, .workspaceTint:
            return dispatchTint(request)
        case .sessionCompanionNew, .sessionCompanionPage, .sessionCompanionDuplicate, .sessionCompanionPageAttach,
             .sessionPage, .sessionCompanionConvert, .sessionCompanionMove, .sessionCompanionPromote,
             .sessionCollapse, .sessionExpand:
            return dispatchCompanionCommand(request)
        case .recentList, .recentOpen, .recentClear:
            if request.cmd == .recentOpen {
                return actions.openRecentClosed(request.target, window: request.args?.window)
            }
            if request.target != nil || request.args?.window != nil {
                return ControlResponse(ok: false, error: "\(request.cmd.rawValue) takes no target or --window")
            }
            return request.cmd == .recentList ? actions.listRecentClosed() : actions.clearRecentClosed()
        case .workspaceFlag:
            guard let mode = ControlToggleMode.parse(request.args?.mode) else {
                return ControlResponse(ok: false, error: "invalid flag mode: \(request.args?.mode ?? "toggle")")
            }
            return actions.setWorkspaceFlag(request.target, window: request.args?.window, mode: mode)
        case .browserLinks:
            if request.target != nil || request.args?.window != nil {
                return ControlResponse(ok: false, error: "browser.links takes no target or --window")
            }
            if let raw = request.args?.mode {
                guard let mode = LinkOpenMode(rawValue: raw) else {
                    return ControlResponse(ok: false, error: "invalid link mode: \(raw)")
                }
                return actions.linkOpenMode(mode)
            }
            return actions.linkOpenMode(nil)
        case .keymapRun:
            guard let name = request.args?.name, !name.isEmpty else {
                return ControlResponse(ok: false, error: "keymap.run requires a command name")
            }
            return actions.runCustomCommand(name: name, target: request.target, window: request.args?.window)
        case .zmxScreen:
            guard let name = request.args?.name?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty,
                  !name.unicodeScalars.contains(where: { $0.properties.isWhitespace || $0.value < 0x20 || $0.value == 0x7f }) else {
                return ControlResponse(ok: false, error: "zmx.screen requires a daemon name")
            }
            if request.args?.all == true, request.args?.lines != nil {
                return ControlResponse(ok: false, error: "use either --all or --lines, not both")
            }
            if let lines = request.args?.lines, lines <= 0 {
                return ControlResponse(ok: false, error: "--lines must be greater than 0")
            }
            return actions.readZmxScreen(name: name, fullBuffer: request.args?.all == true,
                                         lines: request.args?.lines)
        default: return nil
        }
    }
}

@MainActor
extension AppController {
    func readZmxScreen(name: String, fullBuffer: Bool, lines: Int?) -> ControlResponse {
        guard let client = gZmxClient else { return err("zmx is unavailable in this instance") }
        guard let screen = client.screen(name: name, all: fullBuffer || lines != nil) else {
            return err("could not read the zmx screen of \(name)")
        }
        return ControlResponse(ok: true, result: ControlResult(text: lines.map(screen.lastLines) ?? screen.text))
    }

    func submitSessionOverlay(_ target: String?, window: String?, pane: OverlayPane?, value: String) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            if let failure = store.submitHtmlOverlay(id, pane: pane, value: value) { return err(failure.message) }
            reconcile()
            return ok(id)
        }
    }

    func readSurfaceCursor(_ target: String?, window: String?, paneID: String?) -> ControlResponse {
        guard let paneID, !paneID.isEmpty else { return readSurfaceCursor(target, window: window) }
        let target = target?.trimmingCharacters(in: .whitespacesAndNewlines)
        if target == "quick" || target.flatMap(TerminalSurfaceID.init(rawValue:)) != nil {
            return err("surface.cursor: --pane-id takes a session target")
        }
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            guard let pane = store.session(withID: id)?.paneRole(forToken: paneID) else {
                return err("unknown pane id: \(paneID)")
            }
            let kind: TerminalZoomSurface = pane == .right ? .split : (pane == .scratch ? .scratch : .primary)
            return readSurfaceCursor(TerminalSurfaceID(sessionID: id, surface: kind).rawValue, window: window)
        }
    }

    func runCustomCommand(name: String, target: String?, window: String?) -> ControlResponse {
        runCustomCommand(name: name, target: target, window: window, paneID: nil)
    }

    func runCustomCommand(name: String, target: String?, window: String?, paneID: String?) -> ControlResponse {
        guard let command = keymap.commands.first(where: { $0.name == name }) else {
            return err("no custom command named \(name)")
        }
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            guard let session = store.session(withID: id) else { return err("no such session") }
            let origin: GhosttySurface?
            switch resolveControlPanePlacement(nil, paneID: paneID, in: session, requireVisible: false,
                                               invalidPaneError: "a custom command runs in the left or right pane") {
            case .rejected(let response): return response
            case .resolved(_, let pane):
                origin = pane == .right ? splitSurfaces[id] : surfaces[id]
                if pane != nil && origin == nil { return err("pane is unavailable") }
            }
            guard runCustomCommand(command, origin: paneID == nil ? nil : origin, targetSession: session) else {
                return err("command failed to launch: \(name)")
            }
            return ok(id)
        }
    }
}
