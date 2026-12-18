import CGtk
import Foundation
import agtermCore

@MainActor
extension AppController {
    /// Whether a right-click on `surface` opens the terminal menu instead of reaching libghostty: only
    /// with Right-click pastes off (its `right-click-action` is then `ignore`, so the click did nothing),
    /// and only while the program is not capturing the mouse, whose clicks stay its own.
    nonisolated static func terminalMenuOpens(rightClickPaste: Bool, mouseCaptured: Bool, role: LinuxSurfaceRole) -> Bool {
        guard !rightClickPaste, !mouseCaptured else { return false }
        return role == .main || role == .split || role == .scratch
    }

    /// The terminal's right-click menu. Rows other than the clipboard ones are the action palette's own
    /// commands, with its titles, availability and shortcuts.
    func showTerminalContextMenu(for surface: GhosttySurface, x: Double, y: Double) -> Bool {
        guard store.selectedSessionID == surface.sessionID else { return false }
        noteUserActivity()
        let heldSearchEntry = searchEntryCaptureSurvives(contextMenuPopover)
        dismissContextMenu(refocus: false)
        let (context, _) = currentPaletteContext()
        let menu = LinuxMenu()
        menu.section { section in
            section.item("Copy", enabled: surface.hasSelection) { [weak surface] in
                surface?.performBindingAction("copy_to_clipboard")
            }
            section.item("Paste") { [weak surface] in surface?.userPaste() }
            section.item("Select All") { [weak surface] in surface?.performBindingAction("select_all") }
        }
        for group in [[PaletteCommand.find],
                      [.toggleSplit, .toggleHorizontalSplit, .swapPanes, .closeSplit],
                      [.toggleTerminalZoom, .toggleScratch]] {
            menu.section { section in
                for command in group where command.isVisible(in: context) {
                    let run = paletteRun(for: command)
                    section.item(command.title(in: context),
                                 shortcut: command.builtinAction.flatMap(resolvedChord(for:)),
                                 enabled: command.isEnabled(in: context)) { run() }
                }
            }
        }
        presentContextMenu(menu, on: surface.rootWidget, x: x, y: y, keepingCapture: heldSearchEntry)
        return true
    }
}

@MainActor
extension GhosttySurface {
    var hasSelection: Bool { surface.map { ghostty_surface_has_selection($0) } ?? false }

    /// Whether a button event belongs to the terminal menu (a right press that opens it, or that press's
    /// release) rather than to libghostty.
    func terminalMenuTakesButton(_ gesture: OpaquePointer?, pressed: Bool, x: Double, y: Double) -> Bool {
        guard let surface, gesture.map({ gtk_gesture_single_get_current_button($0) }) == 3 else { return false }
        if !pressed {
            defer { rightPressOpenedMenu = false }
            return rightPressOpenedMenu
        }
        // The menu's popover can take the release, so a press always starts from a clear flag.
        rightPressOpenedMenu = false
        guard let controller, AppController.terminalMenuOpens(
            rightClickPaste: linuxSettingsStore().load().rightClickPaste ?? true,
            mouseCaptured: ghostty_surface_mouse_captured(surface), role: role) else { return false }
        rightPressOpenedMenu = controller.showTerminalContextMenu(for: self, x: x, y: y)
        return rightPressOpenedMenu
    }
}
