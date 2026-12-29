import CGtk
import Foundation

@MainActor
extension AppController {
    /// GTK realizes a deck page only when first shown, and a pane reads its starting grid from its widget's allocation.
    func startInBackground(_ id: UUID) {
        guard id != store.selectedSessionID, let stack = sessionStacks[id] else { return }
        let size = deckAllocationSize()
        if size.width > 0, size.height > 0 {
            gtk_widget_measure(W(stack), GTK_ORIENTATION_HORIZONTAL, -1, nil, nil, nil, nil)
            gtk_widget_allocate(W(stack), size.width, size.height, -1, nil)
        }
        realizePanes(id)
        // Creating a surface tells its program that it has focus.
        surfaces[id]?.setFocus(false)
        splitSurfaces[id]?.setFocus(false)
    }

    /// A remote viewer can attach only to a pane whose shell has started.
    func realizePanes(_ id: UUID) {
        surfaces[id]?.realizeWidgetIfNeeded()
        splitSurfaces[id]?.realizeWidgetIfNeeded()
    }
}
