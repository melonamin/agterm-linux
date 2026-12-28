import CGtk
import Foundation
import agtermCore

@MainActor
extension AppController {
    func makePhonesPage(_ settings: AppSettings) -> OpaquePointer? {
        let page = preferencesPage("Phones", name: .phones, icon: "phone-symbolic")
        let group = preferencesGroup("Paired phones")
        let phones = AuthorizedPhones(file: HostIdentity.current().defaultKeysFile)
        do {
            for phone in try phones.list() {
                let row = OpaquePointer(adw_action_row_new())
                adw_preferences_row_set_use_markup(cast(row), 0)
                adw_preferences_row_set_title(cast(row), phone.name)
                adw_action_row_set_subtitle(cast(row), phone.paired)
                let button = preferencesButton("Remove…", handler: unsafeBitCast(removePhone, to: GCallback.self))
                gtk_widget_set_name(W(button), phone.id.uuidString)
                adw_action_row_add_suffix(cast(row), W(button))
                adw_preferences_group_add(cast(group), W(row))
            }
        } catch {
            adw_preferences_group_set_description(cast(group), "Could not read paired phones. Run agtermctl phone list for details.")
        }
        adw_preferences_group_add(cast(group), W(preferencesButton("Add Phone…", handler: unsafeBitCast(addPhone, to: GCallback.self))))
        adw_preferences_page_add(cast(page), cast(group))

        let behavior = preferencesGroup("Alerts and appearance")
        let choices = [0] + MacActivity.idleChoices
        adw_preferences_group_add(cast(behavior), W(preferencesCombo("Inactivity timer",
            values: choices.map { $0 == 0 ? "Off" : "\($0) minutes" },
            selected: choices.firstIndex(of: settings.effectiveMacIdleMinutes ?? 0) ?? 0,
            handler: unsafeBitCast(phoneIdleChanged, to: GCallback.self))))
        adw_preferences_group_add(cast(behavior), W(preferencesSwitch("Use this computer’s theme on phones",
            active: settings.phonesUseTheme == true, handler: unsafeBitCast(phoneThemeChanged, to: GCallback.self))))
        adw_preferences_page_add(cast(page), cast(behavior))

        let ssh = preferencesGroup("SSH server")
        let config = settings.pairingSshd ?? PairingSshd()
        adw_preferences_group_add(cast(ssh), W(preferencesSwitch("Non-standard ssh server",
            active: config.enabled, handler: unsafeBitCast(phoneServerChanged, to: GCallback.self))))
        for (key, title, value) in [("program", "sshd program", config.program), ("config", "Config file", config.config), ("port", "Port", config.port)] {
            let row = OpaquePointer(adw_entry_row_new())
            gtk_widget_set_name(W(row), key)
            adw_preferences_row_set_title(cast(row), title)
            gtk_editable_set_text(row, value)
            connect(row, "changed", unsafeBitCast(phoneEntryChanged, to: GCallback.self))
            adw_preferences_group_add(cast(ssh), W(row))
        }
        adw_preferences_page_add(cast(page), cast(ssh))
        return page
    }

    /// The bundled CLI owns the QR display, invite lifetime and explicit six-digit confirmation.
    fileprivate func pairPhone() {
        guard let id = store.selectedSessionID, let session = store.session(withID: id),
              session.remoteHost == nil, session.content == .terminal, !store.isRemoteWindow else {
            return showToast("Select a local terminal to pair a phone")
        }
        let folder = Bundle.main.executableURL?.deletingLastPathComponent()
        guard let cli = ["agtermctl", "agtermctl-linux"].compactMap({ folder?.appendingPathComponent($0).path })
            .first(where: FileManager.default.isExecutableFile(atPath:)) else { return showToast("Cannot find the bundled agtermctl") }
        var args = [cli, "phone", "pair"]
        switch (linuxSettingsStore().load().pairingSshd ?? PairingSshd()).resolved {
        case .system: break
        case .invalid(let reason): return showToast(reason)
        case .custom(let server):
            args += ["--sshd", server.program]
            if let config = server.config { args += ["--sshd-config", config] }
            if let port = server.port { args += ["--port", String(port)] }
        }
        guard store.openOverlay(id, command: CommandRestore.shellQuotedLine(args), wait: true, sizePercent: 95) else {
            return showToast("Close the current overlay before pairing")
        }
        dismissSettings()
        store.revealSessionOverlay(id)
        reconcile()
    }
}

private let addPhone: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { row, _ in
    controllerForWidget(row)?.pairPhone()
}

private let phoneIdleChanged: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
    let index = Int(adw_combo_row_get_selected(cast(row))) - 1
    let choices = MacActivity.idleChoices
    controllerForWidget(row)?.persist(\.macIdleMinutes, choices.indices.contains(index) ? choices[index] : nil)
}

private let phoneThemeChanged: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
    controllerForWidget(row)?.persist(\.phonesUseTheme, adw_switch_row_get_active(row) != 0 ? true : nil)
    gControlServer.presentationHub.publishAppearance(gControlServer.phoneAppearance)
}

private let phoneServerChanged: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { row, _, _ in
    var config = linuxSettingsStore().load().pairingSshd ?? PairingSshd()
    config.enabled = adw_switch_row_get_active(row) != 0
    controllerForWidget(row)?.persist(\.pairingSshd, config)
}

private let phoneEntryChanged: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { row, _ in
    var config = linuxSettingsStore().load().pairingSshd ?? PairingSshd()
    let value = String(cString: gtk_editable_get_text(row))
    switch String(cString: gtk_widget_get_name(W(row))) {
    case "program": config.program = value
    case "config": config.config = value
    case "port": config.port = value
    default: return
    }
    controllerForWidget(row)?.persist(\.pairingSshd, config)
}

private let removePhone: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { button, _ in
    guard let controller = controllerForWidget(button) else { return }
    let dialog = OpaquePointer(adw_alert_dialog_new("Remove this phone?", "Existing connections stay open until the phone disconnects."))
    gtk_widget_set_name(W(dialog), gtk_widget_get_name(W(button)))
    attachControllerContext(to: dialog, windowID: controller.windowID)
    adw_alert_dialog_add_response(cast(dialog), "cancel", "Cancel")
    adw_alert_dialog_add_response(cast(dialog), "remove", "Remove")
    adw_alert_dialog_set_response_appearance(cast(dialog), "remove", ADW_RESPONSE_DESTRUCTIVE)
    adw_alert_dialog_set_default_response(cast(dialog), "cancel")
    connect(dialog, "response", unsafeBitCast(confirmPhoneRemoval, to: GCallback.self))
    adw_dialog_present(cast(dialog), W(controller.window))
}

private let confirmPhoneRemoval: @MainActor @convention(c) (OpaquePointer?, UnsafePointer<CChar>?, gpointer?) -> Void = { dialog, answer, _ in
    guard let answer, String(cString: answer) == "remove", let controller = controllerForWidget(dialog),
          let id = UUID(uuidString: String(cString: gtk_widget_get_name(W(dialog)))) else { return }
    do {
        let removal = try AuthorizedPhones(file: HostIdentity.current().defaultKeysFile).remove(id)
        controller.rebuildSettings(page: .phones)
        if removal?.keyRemainsElsewhere == true { controller.showToast("This phone’s key is also authorized outside agterm") }
    } catch { controller.showToast("Could not remove the phone") }
}
