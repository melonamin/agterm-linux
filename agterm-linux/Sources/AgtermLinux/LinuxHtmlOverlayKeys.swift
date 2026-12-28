import CGtk
import Foundation
import agtermCore

@MainActor
extension LinuxHtmlOverlayPage {
    func handleNativeKey(_ event: OpaquePointer) -> Bool {
        guard let controller, let slot = store?.htmlOverlaySlot(id) else { return false }
        let keyval = gdk_key_event_get_keyval(event), keycode = gdk_key_event_get_keycode(event)
        let state = UInt32(gdk_event_get_modifier_state(event).rawValue)
        if gdk_keyval_to_lower(keyval) == UInt32(GDK_KEY_f), state & UInt32(GDK_CONTROL_MASK.rawValue) != 0, let textPage {
            textPage.focusSearch(); return true
        }
        if let chord = shortcutChord(fromKeyval: keyval, keycode: keycode, state: state,
                                     context: shortcutKeyContext(event: event, keycode: keycode)),
           let shortcut = linuxFixedShortcut(for: chord) {
            switch shortcut {
            case .fontIncrease: LinuxHtmlOverlayRegistry.shared.stepZoom(FontBindingAction.increase)
            case .fontDecrease: LinuxHtmlOverlayRegistry.shared.stepZoom(FontBindingAction.decrease)
            case .fontReset: LinuxHtmlOverlayRegistry.shared.stepZoom(FontBindingAction.reset)
            default: controller.dispatchFixedShortcut(shortcut, origin: nil)
            }
            return true
        }
        return controller.handleKey(keyval: keyval, keycode: keycode, state: state, sessionID: slot.session.id,
                                    context: shortcutKeyContext(event: event, keycode: keycode))
    }
}

/// Esc on a viewer page (picture, markdown, text) steps back one layer per press: the page's own script closes a
/// file list or clears a search, and an Esc it leaves unhandled closes the viewer. Web pages keep Esc for their forms,
/// and a page companion is its session, which `closeViewerOnEscape` never ends.
@MainActor
extension LinuxHtmlOverlayPage {
    /// WebKit forwards a key the page did not consume to its parent, so this sees only those.
    func installUnhandledEscape(on parent: OpaquePointer) {
        let keys = gtk_event_controller_key_new()
        gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_BUBBLE)
        connect(keys, "key-pressed", unsafeBitCast(onHtmlUnhandledKey as @convention(c)
            (OpaquePointer?, UInt32, UInt32, UInt32, gpointer?) -> gboolean, to: GCallback.self),
            Unmanaged.passUnretained(self).toOpaque())
        gtk_widget_add_controller(W(parent), keys)
    }

    /// A held Esc's repeats never reach the page, so one hold cannot clear the search and then close the viewer.
    /// WebKit's forward of an unhandled press passes through here again with the press's own timestamp.
    func dropsEscapeRepeat(_ event: OpaquePointer) -> Bool {
        guard overlay.source.kind.isViewer, gdk_key_event_get_keyval(event) == UInt32(GDK_KEY_Escape) else { return false }
        let time = gdk_event_get_time(event)
        defer { escapeHeld = true; escapePressTime = time }
        return escapeHeld && time != escapePressTime
    }

    fileprivate func unhandledKey(keyval: UInt32, state: UInt32) -> Bool {
        let modifiers = UInt32(GDK_CONTROL_MASK.rawValue | GDK_ALT_MASK.rawValue | GDK_SHIFT_MASK.rawValue
            | GDK_SUPER_MASK.rawValue)
        guard keyval == UInt32(GDK_KEY_Escape), state & modifiers == 0, gtk_widget_has_focus(W(webView)) != 0,
              store?.closeViewerOnEscape(id) == true else { return false }
        controller?.reconcile()
        return true
    }
}

private let onHtmlUnhandledKey: @MainActor @convention(c)
    (OpaquePointer?, UInt32, UInt32, UInt32, gpointer?) -> gboolean = { _, keyval, _, state, data in
    MainActor.assumeIsolated {
        guard let data else { return 0 }
        let page = Unmanaged<LinuxHtmlOverlayPage>.fromOpaque(data).takeUnretainedValue()
        return page.unhandledKey(keyval: keyval, state: state) ? 1 : 0
    }
}
