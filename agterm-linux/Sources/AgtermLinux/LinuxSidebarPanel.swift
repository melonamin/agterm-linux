import CGtk
import Foundation
import agtermCore

@MainActor
final class LinuxSidebarPanel {
    let root = OpaquePointer(gtk_box_new(GTK_ORIENTATION_VERTICAL, 0))
    private let toggle = OpaquePointer(gtk_button_new())
    private let reload = OpaquePointer(gtk_button_new_from_icon_name("view-refresh-symbolic"))
    private let close = OpaquePointer(gtk_button_new_from_icon_name("window-close-symbolic"))
    private let title = OpaquePointer(gtk_label_new(nil))
    // A size request is only a minimum, and a loaded WebKit view's natural height is its page's;
    // GtkOverlay measures an overlay child but leaves it out of its own size.
    private let slot = OpaquePointer(gtk_overlay_new())

    init() {
        let header = OpaquePointer(gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 2))
        gtk_widget_set_hexpand(W(title), 1)
        gtk_label_set_ellipsize(title, PANGO_ELLIPSIZE_END)
        for (button, tip) in [(toggle, "Toggle Sidebar Panel"), (reload, "Reload"), (close, "Close")] {
            gtk_widget_set_tooltip_text(W(button), tip)
            gtk_widget_set_focusable(W(button), 0)
            gtk_button_set_has_frame(BUTTON(button), 0)
            connect(button, "clicked", unsafeBitCast(panelClicked, to: GCallback.self))
            gtk_box_append(cast(header), W(button))
            if button == toggle { gtk_box_append(cast(header), W(title)) }
        }
        gtk_box_append(cast(root), W(header))
        gtk_box_append(cast(root), W(slot))
        gtk_widget_set_visible(W(root), 0)
    }

    func sync(_ controller: AppController) {
        guard let panel = controller.store.sidebarPanel else {
            gtk_widget_set_visible(W(root), 0)
            return
        }
        let page = LinuxHtmlOverlayRegistry.shared.page(for: panel.overlay, controller: controller, backgroundColor: nil)
        if gtk_widget_get_parent(W(page.root)) == nil {
            gtk_widget_set_focusable(W(page.webView), 0)
            gtk_widget_set_focus_on_click(W(page.webView), 0)
            gtk_overlay_add_overlay(slot, W(page.root))
        }
        gtk_button_set_icon_name(BUTTON(toggle), panel.collapsed ? "pan-end-symbolic" : "pan-down-symbolic")
        gtk_label_set_text(title, panel.overlay.current?.title ?? panel.overlay.identity)
        var height = gtk_widget_get_height(W(controller.windowPointer))
        // A new window has no height yet, and WebKitGTK never draws a page whose first layout is 0 px tall.
        if height == 0 { gtk_window_get_default_size(WIN(controller.windowPointer), nil, &height) }
        let limit = Int(Double(height) * SidebarPanel.maxShare)
        gtk_widget_set_size_request(W(slot), -1, Int32(min(panel.height, limit)))
        gtk_widget_set_visible(W(root), 1)
        gtk_widget_set_visible(W(slot), panel.collapsed ? 0 : 1)
        page.setOnScreen(!panel.collapsed)
    }

    func handle(_ sender: OpaquePointer, in controller: AppController) {
        guard let panel = controller.store.sidebarPanel else { return }
        switch sender {
        case toggle: _ = controller.setSidebarPanelCollapsed(!panel.collapsed, window: nil)
        case close: _ = controller.closeSidebarPanel(window: nil)
        case reload: _ = controller.reloadSidebarPanel(window: nil)
        default: break
        }
    }
}

private let panelClicked: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { sender, _ in
    guard let sender, let controller = controllerForWidget(sender) else { return }
    controller.sidebarRuntime.panel.handle(sender, in: controller)
}

extension AppController {
    func openSidebarPanel(_ options: ControlSidebarPanelOpenOptions, window: String?) -> ControlResponse {
        let controllers = options.allWindows ? Array(gWindows.values) : [self]
        var result = ControlResult()
        for controller in controllers {
            let page = HtmlOverlay(source: .file(path: options.html, grantRoot: options.cwd), javascript: options.javascript, chromeless: true)
            controller.store.openSidebarPanel(SidebarPanel(overlay: page, height: options.height))
            controller.sidebarRuntime.panel.sync(controller)
            if !options.allWindows { result.pageID = page.id.uuidString }
        }
        if options.allWindows { result.text = "opened in \(controllers.count) window(s)" }
        return ControlResponse(ok: true, result: result)
    }

    func closeSidebarPanel(window: String?) -> ControlResponse {
        guard store.closeSidebarPanel() else { return err(AppStore.noSidebarPanel) }
        sidebarRuntime.panel.sync(self)
        return ok()
    }

    func reloadSidebarPanel(window: String?) -> ControlResponse {
        guard store.sidebarPanel != nil else { return err(AppStore.noSidebarPanel) }
        if let failure = store.reloadSidebarPanel() { return err(failure.message) }
        sidebarRuntime.panel.sync(self)
        return ok()
    }

    func setSidebarPanelCollapsed(_ collapsed: Bool, window: String?) -> ControlResponse {
        guard store.setSidebarPanelCollapsed(collapsed) else { return err(AppStore.noSidebarPanel) }
        sidebarRuntime.panel.sync(self)
        return ok()
    }
}
