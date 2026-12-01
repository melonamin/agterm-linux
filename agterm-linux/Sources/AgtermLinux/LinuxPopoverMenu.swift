import CGtk
import Foundation
import agtermCore

/// A context menu built as a `GMenuModel` and shown by `GtkPopoverMenu`, so every menu gets the stock
/// menu behavior (left-aligned rows, sections with separators, nested submenus, shortcut hints, arrow-key
/// navigation, type-to-activate mnemonics) instead of a column of flat buttons.
///
/// Items carry closures. Each becomes a `GSimpleAction` in a private group the popover owns, and its
/// closure runs from the next main-loop iteration: GTK pops the menu down before it activates the item,
/// so the owner's close handling has finished and nothing tears the popover down under its own click.
@MainActor
final class LinuxMenu {
    static let actionPrefix = "menu"

    let model: OpaquePointer
    fileprivate let owner: LinuxMenuActions

    init() {
        model = g_menu_new()
        owner = LinuxMenuActions()
    }

    fileprivate init(owner: LinuxMenuActions) {
        model = g_menu_new()
        self.owner = owner
    }

    /// A separator-delimited group of rows. Empty sections are dropped.
    func section(_ build: (LinuxMenu) -> Void) {
        let section = LinuxMenu(owner: owner)
        build(section)
        guard g_menu_model_get_n_items(cast(section.model)) > 0 else { g_object_unref(RAW(section.model)); return }
        g_menu_append_section(model, nil, cast(section.model))
        g_object_unref(RAW(section.model))
    }

    func item(_ title: String, shortcut: Chord? = nil, enabled: Bool = true,
              _ action: @escaping @MainActor () -> Void) {
        let name = owner.add(enabled: enabled, action)
        let item: OpaquePointer = g_menu_item_new(title, "\(Self.actionPrefix).\(name)")
        decorate(item, shortcut: shortcut)
        g_menu_append_item(model, item)
        g_object_unref(RAW(item))
    }

    /// A row that shows a check mark; activating it runs `action` like any other row.
    func toggle(_ title: String, checked: Bool, enabled: Bool = true, _ action: @escaping @MainActor () -> Void) {
        let name = owner.add(enabled: enabled, state: checked, action)
        let item: OpaquePointer = g_menu_item_new(title, "\(Self.actionPrefix).\(name)")
        g_menu_append_item(model, item)
        g_object_unref(RAW(item))
    }

    func submenu(_ title: String, _ build: (LinuxMenu) -> Void) {
        let submenu = LinuxMenu(owner: owner)
        build(submenu)
        guard g_menu_model_get_n_items(cast(submenu.model)) > 0 else { g_object_unref(RAW(submenu.model)); return }
        let item: OpaquePointer = g_menu_item_new_submenu(title, cast(submenu.model))
        decorate(item, shortcut: nil)
        g_menu_append_item(model, item)
        g_object_unref(RAW(item))
        g_object_unref(RAW(submenu.model))
    }

    /// A row hosting an arbitrary widget (the tint swatches), attached when the popover is built.
    func custom(_ widget: OpaquePointer) {
        let id = "custom\(owner.customWidgets.count)"
        owner.customWidgets.append((id, widget))
        g_object_ref_sink(RAW(widget))
        let item: OpaquePointer = g_menu_item_new(nil, nil)
        g_menu_item_set_attribute_value(item, "custom", g_variant_new_string(id))
        g_menu_append_item(model, item)
        g_object_unref(RAW(item))
    }

    /// A popover for this menu, not yet parented. Nested submenus open beside their row, as in a desktop
    /// context menu, rather than sliding over it.
    func makePopover() -> OpaquePointer {
        let popover = OpaquePointer(gtk_popover_menu_new_from_model_full(cast(model), GTK_POPOVER_MENU_NESTED))!
        gtk_popover_set_has_arrow(POPOVER(popover), 0)
        gtk_widget_insert_action_group(W(popover), Self.actionPrefix, owner.group)
        for (id, widget) in owner.customWidgets {
            _ = gtk_popover_menu_add_child(popover, W(widget), id)
            g_object_unref(RAW(widget))
        }
        owner.customWidgets.removeAll()
        Self.labelOnMap(popover)
        // The popover holds the group; the builder's reference goes with the model.
        g_object_set_data_full(cast(popover), "agterm-menu-model", RAW(model), { g_object_unref($0) })
        return popover
    }

    /// GTK 4.14's menu rows point `labelled-by` at a label that yields no name, so screen readers (and the
    /// AT-SPI suites) see nameless rows. Each menu and nested submenu relabels its rows from their own text
    /// when it maps, after GTK has built them.
    private static func labelOnMap(_ popover: OpaquePointer) {
        guard g_object_get_data(cast(popover), "agterm-menu-labels") == nil else { return }
        g_object_set_data(cast(popover), "agterm-menu-labels", UnsafeMutableRawPointer(bitPattern: 1))
        connect(popover, "map", unsafeBitCast(onMenuPopoverMap, to: GCallback.self))
    }

    fileprivate static func labelModelButtons(in widget: UnsafeMutablePointer<GtkWidget>?) {
        guard let widget else { return }
        if let type = g_type_name_from_instance(UnsafeMutableRawPointer(widget).assumingMemoryBound(to: GTypeInstance.self)) {
            switch String(cString: type) {
            case "GtkModelButton":
                var text = GValue()
                g_value_init(&text, GType(64))   // G_TYPE_STRING
                g_object_get_property(UnsafeMutableRawPointer(widget).assumingMemoryBound(to: GObject.self), "text", &text)
                if let label = g_value_get_string(&text), label.pointee != 0 {
                    gtk_accessible_reset_relation(OpaquePointer(widget), GTK_ACCESSIBLE_RELATION_LABELLED_BY)
                    setAccessibleLabel(OpaquePointer(widget), String(cString: label))
                }
                g_value_unset(&text)
            case "GtkPopoverMenu":
                labelOnMap(OpaquePointer(widget))
            default:
                break
            }
        }
        var child = gtk_widget_get_first_child(widget)
        while let current = child {
            labelModelButtons(in: current)
            child = gtk_widget_get_next_sibling(current)
        }
    }

    private func decorate(_ item: OpaquePointer, shortcut: Chord?) {
        if let accel = shortcut.flatMap(LinuxMenuAccelerator.string) {
            g_menu_item_set_attribute_value(item, "accel", g_variant_new_string(accel))
        }
    }
}

/// The action group behind one menu (shared by its sections and submenus).
@MainActor
private final class LinuxMenuActions {
    nonisolated(unsafe) let group = OpaquePointer(g_simple_action_group_new()!)
    var customWidgets: [(String, OpaquePointer)] = []
    private var count = 0

    deinit { g_object_unref(RAW(group)) }

    func add(enabled: Bool, state: Bool? = nil, _ action: @escaping @MainActor () -> Void) -> String {
        count += 1
        let name = "a\(count)"
        let simple: OpaquePointer = if let state {
            g_simple_action_new_stateful(name, nil, g_variant_new_boolean(state ? 1 : 0))
        } else {
            g_simple_action_new(name, nil)
        }
        g_simple_action_set_enabled(simple, enabled ? 1 : 0)
        let box = Unmanaged.passRetained(LinuxMenuClosure(action)).toOpaque()
        g_object_set_data_full(cast(simple), "agterm-menu-action", box, { data in
            if let data { Unmanaged<LinuxMenuClosure>.fromOpaque(data).release() }
        })
        connect(simple, "activate", unsafeBitCast(onMenuAction, to: GCallback.self))
        g_action_map_add_action(group, simple)
        g_object_unref(RAW(simple))
        return name
    }
}

@MainActor
private final class LinuxMenuClosure {
    let run: @MainActor () -> Void
    init(_ run: @escaping @MainActor () -> Void) { self.run = run }
}

private let onMenuAction: @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { action, _, _ in
    guard let action, let data = g_object_get_data(cast(action), "agterm-menu-action") else { return }
    let closure = Unmanaged<LinuxMenuClosure>.fromOpaque(data).retain()
    let address = Int(bitPattern: closure.toOpaque())
    runOnMain {
        MainActor.assumeIsolated {
            guard let pointer = UnsafeMutableRawPointer(bitPattern: address) else { return }
            let held = Unmanaged<LinuxMenuClosure>.fromOpaque(pointer)
            held.takeUnretainedValue().run()
            held.release()
        }
    }
}

private let onMenuPopoverMap: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { popover, _ in
    MainActor.assumeIsolated { LinuxMenu.labelModelButtons(in: W(popover)) }
}

/// GTK accelerator strings for the menu's shortcut column. Display only: the window's own key handling
/// still owns every chord.
enum LinuxMenuAccelerator {
    static func string(_ chord: Chord) -> String? {
        var accel = ""
        if chord.mods.contains(.control) { accel += "<Control>" }
        if chord.mods.contains(.command) { accel += "<Super>" }
        if chord.mods.contains(.option) { accel += "<Alt>" }
        if chord.mods.contains(.shift) { accel += "<Shift>" }
        let names = ["return": "Return", "enter": "Return", "left": "Left", "right": "Right", "up": "Up",
                     "down": "Down", "tab": "Tab", "space": "space", "escape": "Escape", "`": "grave",
                     "+": "plus", "-": "minus", "=": "equal", ",": "comma", ".": "period", "/": "slash",
                     "backspace": "BackSpace", "delete": "Delete", "home": "Home", "end": "End",
                     "pageup": "Page_Up", "pagedown": "Page_Down", "[": "bracketleft", "]": "bracketright"]
        let key = chord.key.lowercased()
        if let name = names[key] {
            accel += name
        } else if key.count == 1 {
            accel += key
        } else if key.hasPrefix("f"), Int(key.dropFirst()) != nil {
            accel += key.uppercased()
        } else {
            return nil
        }
        return accel
    }
}

/// Name a widget for assistive technology.
@MainActor
func setAccessibleLabel(_ widget: OpaquePointer, _ text: String) {
    var property = GTK_ACCESSIBLE_PROPERTY_LABEL
    var value = GValue()
    gtk_accessible_property_init_value(property, &value)
    text.withCString { g_value_set_string(&value, $0) }
    gtk_accessible_update_property_value(widget, 1, &property, &value)
    g_value_unset(&value)
}
