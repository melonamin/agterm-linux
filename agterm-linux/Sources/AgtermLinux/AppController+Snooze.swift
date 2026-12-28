import CGtk
import Foundation
import agtermCore

extension AppController {
    func selectSession(_ target: String?, window: String?, reveal: Bool) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            selectSession(id, userInitiated: false, reveal: reveal)
            return ok(id)
        }
    }

    func snoozeSession(_ target: String?, window: String?, until: Date?, wake: SnoozeWakeMode?) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            if let refusal = store.applySnooze(id, until: until, mode: wake) { return err(refusal) }
            reconcile()
            return ok(id)
        }
    }

    func unsnoozeSession(_ target: String?, window: String?) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            store.unsnooze([id])
            reconcile()
            return ok(id)
        }
    }

    func showSnoozed() {
        showSessionPicker(attention: false, anchor: sidebarRuntime.snoozedButton.flatMap { gtk_widget_get_mapped(W($0)) != 0 ? $0 : nil } ?? titleWidget, snoozed: true)
    }

    func snoozeSelected(_ preset: String?) {
        guard let preset, let seconds = SessionSnooze.preset(preset), let id = store.selectedSessionID else { return }
        store.snooze([id], until: Date().addingTimeInterval(seconds))
        reconcile()
    }

    func appendSnoozeItems(to section: LinuxMenu, targets: [UUID]) {
        guard let first = targets.first.flatMap({ store.session(withID: $0) }) else { return }
        let owner = targets.count == 1 ? store.snoozeOwner(of: first) : nil
        let editsParent = owner.map { $0.id != first.id } ?? false
        let ids = owner.map { [$0.id] } ?? targets
        section.submenu(SessionSnooze.snoozeForTitle(editsParent: editsParent)) { menu in
            for preset in SessionSnooze.presets {
                menu.item(SessionSnooze.presetTitle(preset.name)) { [weak self] in
                    guard let self else { return }
                    dismissContextMenu()
                    store.snooze(ids, until: Date().addingTimeInterval(preset.seconds))
                    reconcile()
                }
            }
        }
        if let owner {
            section.submenu(SessionSnooze.wakeModeTitle(editsParent: editsParent)) { menu in
                for mode in SnoozeWakeMode.allCases {
                    menu.toggle(mode.title, checked: store.snoozeMode(of: owner) == mode) { [weak self] in
                        self?.dismissContextMenu()
                        self?.store.setSnoozeMode(owner.id, mode: mode)
                        self?.reconcile()
                    }
                }
            }
        }
        if targets.contains(where: { store.session(withID: $0).map(store.isSnoozed) == true }) {
            section.item(SessionSnooze.unsnoozeTitle(wakesParent: store.hasSnoozedParent(first))) { [weak self] in
                self?.dismissContextMenu()
                self?.store.unsnooze(targets)
                self?.reconcile()
            }
        }
    }
}

let onSnoozedButton: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { button, _ in
    controllerForWidget(button)?.showSnoozed()
}

let onWakeModeChanged: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
    guard let controller = controllerForWidget(row) else { return }
    let modes = SnoozeWakeMode.allCases
    let index = Int(adw_combo_row_get_selected(cast(row)))
    guard modes.indices.contains(index) else { return }
    controller.persist(\.snoozeWakeMode, modes[index].rawValue)
    for window in gWindows.values { window.store.snoozeWakeDefault = modes[index] }
}
