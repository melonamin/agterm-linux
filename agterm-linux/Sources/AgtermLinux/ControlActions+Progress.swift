import CGtk
import Foundation
import Observation
import agtermCore

extension GhosttySurface {
    func didHoldChildExit() {
        childExitHeld = true
        // A replacement can inherit the same pane token before the queued exit runs.
        if let store = controller?.store, let row = store.session(withID: sessionID), row.progressSlot(of: self) != nil {
            store.clearProgress(token: progressToken, reason: .exited)
            // A short-lived command may start and exit between daemon inventory reads.
            if let controller, let catalog = gControlServer.originCatalogs[controller.windowID] {
                catalog.markDirty()
                if let pane = UUID(uuidString: paneToken), catalog.projection.evidence.runs(pane) {
                    gControlServer.refreshOriginEvidence { _ in }
                }
            }
        }
        onExitHeld?()
    }
}

extension AppController {
    func setSessionProgress(_ target: String?, window: String?, write: ControlProgressWrite) -> ControlResponse {
        guard GhosttyApp.shared.progressStyle else { return err("progress bars are off (progress-style = false)") }
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            guard let session = store.session(withID: id) else { return err("no such session") }
            switch store.writeProgress(write, session: session) {
            case .success(let slot): return ControlResponse(ok: true, result: ControlResult(id: id.uuidString, pane: slot.rawValue))
            case .failure(let refusal): return err(refusal.message)
            }
        }
    }

    func applyProgressBar(_ bar: OpaquePointer, progress shown: ShownProgress?) {
        gtk_widget_set_visible(W(bar), shown == nil ? 0 : 1)
        gtk_widget_set_tooltip_text(W(bar), shown?.label)
        for state in ["error", "pause", "indeterminate", "moving"] {
            gtk_widget_remove_css_class(W(bar), state)
        }
        guard let progress = shown?.progress else { return }
        if progress.state != .set { gtk_widget_add_css_class(W(bar), progress.state.rawValue) }
        if progress.state == .indeterminate, !linuxPrefersReducedMotion(gtk_settings_get_default()) {
            gtk_widget_add_css_class(W(bar), "moving")
        }
        gtk_progress_bar_set_fraction(bar, Double(progress.percent ?? 100) / 100)
    }

    /// Progress publishes after coalescing and on expiry, outside the original control or OSC callback.
    func observeSessionProgress() {
        withObservationTracking {
            // Expiry and blocked episodes can change row visibility without a GTK action.
            _ = store.snoozeHiddenIDs()
            for workspace in store.workspaces {
                for session in workspace.sessions { _ = store.shownProgress(of: session) }
            }
        } onChange: { [weak self] in
            MainActorHop.enqueue {
                guard let self, gWindows[self.windowID] === self else { return }
                self.observeSessionProgress()
                self.syncSidebar()
                self.updateTitle()
            }
        }
    }
}
