import agtermCore
import CGtk

@MainActor
extension GhosttySurface {
    /// Lets the engine surface start at an estimated size instead of waiting for GTK's allocation.
    func realizeWidgetIfNeeded() {
        waitsForSize = false
        gtk_widget_realize(W(glArea))
        if cancelSizeDeadline != nil { createSurface() }
    }

    func initialSize(fillsDeck: Bool = true) -> GhosttySurfaceGeometry.Size? {
        let host = hostSizeIsStale ? nil : gtk_widget_get_parent(W(rootWidget))
        return GhosttySurfaceGeometry.initialBackingSize(
            gtkWidth: gtk_widget_get_width(W(glArea)),
            gtkHeight: gtk_widget_get_height(W(glArea)),
            scaleFactor: gtk_widget_get_scale_factor(W(glArea)),
            storedFallback: sizeFallback,
            hostFallback: host.map { (width: gtk_widget_get_width($0), height: gtk_widget_get_height($0)) },
            deckFallback: fillsDeck ? controller?.deckAllocationSize() : nil)
    }

    /// GTK stops laying out the panes while scratch or a full overlay is in front of them.
    /// A split has no better estimate than their last size.
    private var hostSizeIsStale: Bool {
        guard let controller, let panes = controller.sessionPanes[sessionID],
              controller.store.session(withID: sessionID)?.isSplit != true else { return false }
        return gtk_widget_get_child_visible(W(panes)) == 0
    }

    /// A pane's first allocation is not its last while a saved split ratio is still to be applied.
    var hasSettledSize: Bool {
        guard controller?.splitRatioRestore.isSuppressed(sessionID) != true else { return false }
        return initialSize(fillsDeck: controller?.store.session(withID: sessionID)?.isSplit != true) != nil
    }

    /// GTK sends no resize to a window it never draws, and that window's shell has to start too.
    func awaitSize() {
        guard cancelSizeDeadline == nil else { return }
        cancelSizeDeadline = MainTimer.schedule(after: 1) { [weak self] in self?.realizeWidgetIfNeeded() }
    }

    /// GTK reports a new size in the middle of a frame.
    func resumeSizeWait() {
        guard cancelSizeDeadline != nil else { return }
        MainTimer.schedule(after: 0) { [weak self] in
            guard let self, cancelSizeDeadline != nil else { return }
            createSurface()
        }
    }

    func cancelPendingCreation() {
        awaitingSpawnPermit = false
        cancelSizeDeadline?()
        cancelSizeDeadline = nil
    }
}
