import CGtk
import agtermCore

@MainActor
@discardableResult
func linuxHeaderToggle(_ header: OpaquePointer?, _ icon: String, _ tooltip: String,
                       _ callback: @escaping @convention(c) (OpaquePointer?, gpointer?) -> Void,
                       packStart: Bool = false) -> OpaquePointer? {
    let button = OpaquePointer(gtk_button_new_from_icon_name(icon))
    gtk_widget_set_tooltip_text(W(button), tooltip)
    // Chrome must never own the keyboard; `can-focus` stays untouched so Tab and screen readers still
    // reach the button (`.claude/rules/main-loop.md`).
    gtk_widget_set_focus_on_click(W(button), 0)
    connect(button, "clicked", unsafeBitCast(callback, to: GCallback.self))
    if packStart {
        adw_header_bar_pack_start(header, W(button))
    } else {
        adw_header_bar_pack_end(header, W(button))
    }
    return button
}

@MainActor
func linuxHeaderSeparator(_ header: OpaquePointer?) -> OpaquePointer? {
    let separator = OpaquePointer(gtk_separator_new(GTK_ORIENTATION_VERTICAL))
    gtk_widget_set_margin_top(W(separator), 8)
    gtk_widget_set_margin_bottom(W(separator), 8)
    adw_header_bar_pack_end(header, W(separator))
    return separator
}

@MainActor
extension AppController {
    func installInterfaceTitle(in header: OpaquePointer?) {
        titleWidget = OpaquePointer(adw_window_title_new("", ""))
        adw_header_bar_set_title_widget(header, W(titleWidget))
    }

    func registerInterfaceWidgets(sidebarToggle: OpaquePointer?) {
        interfaceWidgets = [
            .sidebarToggle: sidebarToggle,
            .snoozed: sidebarRuntime.snoozedButton,
            .recentSessions: recentSessionsButton,
            .scratch: scratchToggleBtn,
            .split: splitToggleBtn,
            .dashboard: dashboardButton,
            .quickTerminal: quickToggleBtn,
            .newWorkspace: footerNewWorkspaceButton,
            .newSession: footerNewSessionButton,
            .flaggedView: footerFlaggedButton,
            .focusFilter: footerFocusFilterButton
        ].compactMapValues { $0 }
    }

    func makeInterfaceSettingsPage(_ settings: AppSettings) -> OpaquePointer? {
        let page = preferencesPage("Interface", name: .interface, icon: "preferences-desktop-display-symbolic")
        addInterfaceGroup("Title Bar", section: .titleBar, settings: settings, to: page)
        addInterfaceGroup("Sidebar", section: .sidebar, settings: settings, to: page)
        let behavior = preferencesGroup("Sidebar Behavior")
        adw_preferences_group_add(
            cast(behavior),
            W(preferencesSwitch(
                "Click a workspace row to expand or collapse",
                active: settings.workspaceRowClickExpands ?? true,
                handler: unsafeBitCast(onWorkspaceRowClickExpandsChanged, to: GCallback.self))))
        let modes = SnoozeWakeMode.allCases
        adw_preferences_group_add(cast(behavior), W(preferencesCombo(
            "Snooze wake mode", values: modes.map(\.title),
            selected: modes.firstIndex(of: settings.effectiveSnoozeWakeMode) ?? 0,
            handler: unsafeBitCast(onWakeModeChanged, to: GCallback.self))))
        adw_preferences_page_add(cast(page), cast(behavior))
        let windows = preferencesGroup("Multiple Windows")
        adw_preferences_group_add(
            cast(windows),
            W(preferencesSwitch(
                "Show sidebar only in the active window",
                active: settings.autoHideSidebarInactiveWindows ?? false,
                handler: unsafeBitCast(onAutoHideInactiveSidebarsChanged, to: GCallback.self))))
        adw_preferences_page_add(cast(page), cast(windows))
        return page
    }

    private func addInterfaceGroup(_ title: String, section: InterfaceElement.Section,
                                   settings: AppSettings, to page: OpaquePointer?) {
        let group = preferencesGroup(title)
        for element in InterfaceElement.allCases where element.section == section {
            guard let row = preferencesSwitch(
                element.displayName,
                active: !settings.isInterfaceElementHidden(element),
                handler: unsafeBitCast(onInterfaceElementChanged, to: GCallback.self)
            ) else { continue }
            settingsInterfaceRows[row] = element
            adw_preferences_group_add(cast(group), W(row))
        }
        if section == .sidebar {
            let modes = SessionInfoDisplay.allCases
            adw_preferences_group_add(cast(group), W(preferencesCombo(
                "Session info", values: modes.map(\.displayName),
                selected: modes.firstIndex(of: settings.effectiveSessionInfoDisplay) ?? 0,
                handler: unsafeBitCast(onSessionInfoDisplayChanged, to: GCallback.self))))
        }
        adw_preferences_page_add(cast(page), cast(group))
    }

    func interfaceElementChanged(_ row: OpaquePointer?) {
        guard let row, let element = settingsInterfaceRows[row] else { return }
        setInterfaceElementVisible(element, visible: adw_switch_row_get_active(row) != 0)
    }
}

private let onSessionInfoDisplayChanged: @MainActor @convention(c)
    (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
        MainActor.assumeIsolated {
            guard let controller = controllerForWidget(row) else { return }
            let modes = SessionInfoDisplay.allCases
            let index = Int(adw_combo_row_get_selected(cast(row)))
            guard modes.indices.contains(index) else { return }
            let mode = modes[index]
            controller.persist(\.sessionInfoDisplay, mode == .always ? nil : mode.rawValue)
            for window in gWindows.values { window.syncSidebar() }
        }
    }

private let onInterfaceElementChanged: @MainActor @convention(c)
    (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
        MainActor.assumeIsolated { controllerForWidget(row)?.interfaceElementChanged(row) }
    }

private let onAutoHideInactiveSidebarsChanged: @MainActor @convention(c)
    (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
        MainActor.assumeIsolated {
            controllerForWidget(row)?.setAutoHideInactiveSidebars(
                adw_switch_row_get_active(row) != 0)
        }
    }

private let onWorkspaceRowClickExpandsChanged: @MainActor @convention(c)
    (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
        MainActor.assumeIsolated {
            controllerForWidget(row)?.setWorkspaceRowClickExpands(
                adw_switch_row_get_active(row) != 0)
        }
    }

extension AppController {
    func installHistoryButtons(in header: OpaquePointer?) {
        sidebarRuntime.historyBack = linuxHeaderToggle(header, "go-previous-symbolic", LinuxChromeTooltip.text("Back", .sessionBack),
            { button, _ in MainActor.assumeIsolated { controllerForWidget(button)?.navigate(.back) } }, packStart: true)
        sidebarRuntime.historyForward = linuxHeaderToggle(header, "go-next-symbolic", LinuxChromeTooltip.text("Forward", .sessionForward),
            { button, _ in MainActor.assumeIsolated { controllerForWidget(button)?.navigate(.forward) } }, packStart: true)
    }

    func updateHistoryButtons(_ settings: AppSettings) {
        let visible = !settings.isInterfaceElementHidden(.backForward)
        for (button, direction) in [(sidebarRuntime.historyBack, SessionNavigation.back), (sidebarRuntime.historyForward, .forward)] {
            guard let button else { continue }
            gtk_widget_set_visible(W(button), visible ? 1 : 0)
            gtk_widget_set_sensitive(W(button), visible && store.canNavigateHistory(direction) ? 1 : 0)
        }
    }
}
