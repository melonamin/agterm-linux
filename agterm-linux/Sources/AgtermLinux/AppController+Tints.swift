import CGtk
import Foundation
import agtermCore

@MainActor
extension AppController {
    func applySidebarTint(_ tint: SidebarTint?, icon: OpaquePointer?, name: OpaquePointer?) {
        for (part, widget) in [(TintPart.icon, icon), (.name, name)] {
            guard let widget else { continue }
            for color in TintColor.allCases { gtk_widget_remove_css_class(W(widget), "agterm-tint-\(color.rawValue)") }
            let style = gtk_widget_get_style_context(W(widget))
            if let old = g_object_get_data(cast(widget), "agterm-custom-tint") {
                gtk_style_context_remove_provider(style, OpaquePointer(old))
                g_object_set_data_full(cast(widget), "agterm-custom-tint", nil, nil)
            }
            guard let tint, tint.shows(part) else { continue }
            switch tint.color {
            case .named(let color): gtk_widget_add_css_class(W(widget), "agterm-tint-\(color.rawValue)")
            case .hex(let color):
                let provider = OpaquePointer(gtk_css_provider_new())
                gtk_css_provider_load_from_string(cast(provider), "* { color: \(color); }")
                gtk_style_context_add_provider(style, provider, 653)
                g_object_set_data_full(cast(widget), "agterm-custom-tint", RAW(provider), releaseCustomTint)
            }
        }
    }

    /// A swatch row for the named colors, then a Tint submenu for where the tint shows and Clear Tint.
    func appendTintMenu(to menu: LinuxMenu, sessionIDs: [UUID]? = nil, workspaceID: UUID? = nil) {
        func recolor(_ color: TintColor?) {
            if let workspaceID {
                let current = store.workspaces.first { $0.id == workspaceID }?.tint
                setTintFromGUI(color.map { SidebarTint.recolor(current, to: .named($0), startingOn: LinuxTintPlacement.parts) }, id: workspaceID, workspace: true)
            } else if let color {
                for id in sessionIDs ?? [] {
                    setTintFromGUI(SidebarTint.recolor(store.session(withID: id)?.tint, to: .named(color), startingOn: LinuxTintPlacement.parts), id: id)
                }
            } else { for id in sessionIDs ?? [] { setTintFromGUI(nil, id: id) } }
            syncSidebar()
        }
        let tints = workspaceID.map { id in [store.workspaces.first { $0.id == id }?.tint] }
            ?? (sessionIDs ?? []).map { store.session(withID: $0)?.tint }
        let current: TintColor? = tints.count == 1 ? tints[0].flatMap {
            if case .named(let color) = $0.color { return color }
            return nil
        } : nil
        // The swatches sit in the menu itself: GTK attaches custom rows only to the top-level popover.
        menu.custom(makeTintSwatches(current: current) { [weak self] color in
            self?.dismissContextMenu()
            recolor(color)
        })
        menu.submenu("Tint") { submenu in
            submenu.section { section in
                if let custom = tints.compactMap({ $0?.color }).first, case .hex(let color) = custom {
                    section.item("Custom \(color)", enabled: false) {}
                }
                let placed = tints.compactMap { $0?.parts }
                let enabled = !tints.isEmpty && tints.allSatisfy { $0 != nil }
                for (title, parts) in [("Show on Icon", Set([TintPart.icon])), ("Show on Name", Set([TintPart.name])),
                                       ("Show on Icon and Name", Set(TintPart.allCases))] {
                    section.toggle(title, checked: enabled && placed.allSatisfy { Set($0) == parts }, enabled: enabled) { [weak self] in
                        guard let self else { return }
                        LinuxTintPlacement.parts = parts
                        if let workspaceID {
                            let current = self.store.workspaces.first { $0.id == workspaceID }?.tint
                            self.setTintFromGUI(SidebarTint.place(current, on: parts), id: workspaceID, workspace: true)
                        } else {
                            for id in sessionIDs ?? [] { self.setTintFromGUI(SidebarTint.place(self.store.session(withID: id)?.tint, on: parts), id: id) }
                        }
                        self.syncSidebar()
                    }
                }
            }
            submenu.section { $0.item("Clear Tint") { recolor(nil) } }
        }
    }

    /// Round color buttons in one row, named for assistive technology and tooltips by their color.
    private func makeTintSwatches(current: TintColor?, pick: @escaping @MainActor (TintColor) -> Void) -> OpaquePointer {
        let grid = OpaquePointer(gtk_grid_new())!
        gtk_grid_set_column_spacing(cast(grid), 4)
        gtk_grid_set_row_spacing(cast(grid), 4)
        gtk_widget_set_halign(W(grid), GTK_ALIGN_CENTER)
        for margin in [gtk_widget_set_margin_top, gtk_widget_set_margin_bottom] { margin(W(grid), 4) }
        for (index, color) in TintColor.allCases.enumerated() {
            let button = OpaquePointer(gtk_button_new())!
            let name = color.rawValue.capitalized
            gtk_widget_set_tooltip_text(W(button), name)
            var property = GTK_ACCESSIBLE_PROPERTY_LABEL
            var value = GValue()
            gtk_accessible_property_init_value(property, &value)
            name.withCString { g_value_set_string(&value, $0) }
            gtk_accessible_update_property_value(button, 1, &property, &value)
            g_value_unset(&value)
            gtk_widget_add_css_class(W(button), "agterm-tint-swatch")
            gtk_widget_add_css_class(W(button), "agterm-tint-fill-\(color.rawValue)")
            if color == current { gtk_widget_add_css_class(W(button), "agterm-tint-current") }
            gtk_widget_set_focus_on_click(W(button), 0)
            connectAction(button) { pick(color) }
            gtk_grid_attach(cast(grid), W(button), Int32(index), 0, 1, 1)
        }
        return grid
    }

    /// New Companion, Duplicate as Companion and the companion placement row, for a single session.
    func appendCompanionItems(to section: LinuxMenu, targets: [UUID]) {
        guard targets.count == 1, let id = targets.first else { return }
        section.item("New Companion", shortcut: resolvedChord(for: .newCompanion)) { [weak self] in
            guard let self else { return }
            self.dismissContextMenu()
            self.newCompanionFromGUI(target: id)
        }
        if store.session(withID: id)?.content == .terminal {
            section.item("Duplicate as Companion",
                         shortcut: resolvedChord(for: .duplicateCompanion)) { [weak self] in
                guard let self else { return }
                self.dismissContextMenu()
                self.newCompanionFromGUI(duplicate: true, target: id)
            }
        }
        appendCompanionPlacementItem(to: section, session: id)
    }

    func showSessionTintPalette() {
        guard let id = store.selectedSessionID else { return }
        showPalette()
        paletteAll = LinuxPaletteList(items: TintColor.allCases.map { color in
            (row: LinuxPaletteRow(title: color.rawValue.capitalized), run: { [weak self] in
                guard let self else { return }
                self.setTintFromGUI(SidebarTint.recolor(self.store.session(withID: id)?.tint, to: color), id: id)
                self.syncSidebar()
            })
        } + [(row: LinuxPaletteRow(title: "Clear Tint"), run: { [weak self] in
            self?.setTintFromGUI(nil, id: id); self?.syncSidebar()
        })])
        filterPalette("")
    }
}

@MainActor
func installLinuxTintCSS() {
    guard let display = gdk_display_get_default() else { return }
    let provider = OpaquePointer(gtk_css_provider_new())
    let colors = ["red": "red_3", "orange": "orange_3", "yellow": "yellow_4", "green": "green_4",
                  "blue": "blue_3", "purple": "purple_3", "gray": "light_5",
                  "teal": "#219080", "pink": "#d56199", "brown": "brown_3", "indigo": "#6364c9", "mint": "#69c9a1"]
    let css = colors.map { key, value in
        let color = value.hasPrefix("#") ? value : "@" + value
        return ".agterm-tint-\(key) { color: \(color); }\n.agterm-tint-swatch.agterm-tint-fill-\(key) { background: \(color); }"
    }.joined(separator: "\n")
    let current = ".agterm-tint-swatch.agterm-tint-current { box-shadow: 0 0 0 2px @popover_bg_color, 0 0 0 4px @window_fg_color; }"
    gtk_css_provider_load_from_string(cast(provider), css + "\n" + current)
    gtk_style_context_add_provider_for_display(display, provider, 652)
    g_object_unref(RAW(provider))
}

@MainActor private enum LinuxTintPlacement { static var parts: Set<TintPart> = [.icon] }
private let releaseCustomTint: @convention(c) (gpointer?) -> Void = { data in
    if let data { g_object_unref(data) }
}
