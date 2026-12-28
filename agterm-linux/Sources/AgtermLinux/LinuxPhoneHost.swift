import CGtk
import Foundation
import agtermCore

/// logind reports lock and idle changes through PropertiesChanged. Missing readings count as active.
@MainActor
final class LinuxDesktopActivity {
    static let shared = LinuxDesktopActivity()
    private var proxy: UnsafeMutablePointer<GDBusProxy>?

    private init() {
        // The auto alias selects the calling process's session but logind emits changes only on
        // its canonical object. Resolve the ID through the manager before caching any activity.
        g_dbus_proxy_new_for_bus(G_BUS_TYPE_SYSTEM, GDBusProxyFlags(rawValue: 1 << 2), nil,
                                 "org.freedesktop.login1", "/org/freedesktop/login1/session/auto",
                                 "org.freedesktop.login1.Session", nil, { _, result, _ in
            guard let alias = g_dbus_proxy_new_for_bus_finish(result, nil) else { return }
            defer { g_object_unref(alias) }
            guard let id = g_dbus_proxy_get_cached_property(alias, "Id") else { return }
            defer { g_variant_unref(id) }
            var argument: OpaquePointer? = id
            g_dbus_connection_call(g_dbus_proxy_get_connection(alias), "org.freedesktop.login1",
                                   "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "GetSession",
                                   g_variant_new_tuple(&argument, 1), nil, GDBusCallFlags(rawValue: 0), 5000, nil, { source, result, _ in
                guard let reply = g_dbus_connection_call_finish(OpaquePointer(source), result, nil) else { return }
                defer { g_variant_unref(reply) }
                guard let path = g_variant_get_child_value(reply, 0) else { return }
                defer { g_variant_unref(path) }
                guard let name = g_variant_get_string(path, nil) else { return }
                g_dbus_proxy_new_for_bus(G_BUS_TYPE_SYSTEM, GDBusProxyFlags(rawValue: 1 << 2), nil,
                                         "org.freedesktop.login1", name, "org.freedesktop.login1.Session", nil, { _, result, _ in
                    MainActor.assumeIsolated { LinuxDesktopActivity.shared.proxy = g_dbus_proxy_new_for_bus_finish(result, nil) }
                }, nil)
            }, nil)
        }, nil)
    }

    var inUse: Bool {
        guard let proxy else { return true }
        func flag(_ key: String) -> Bool? {
            guard let value = g_dbus_proxy_get_cached_property(proxy, key) else { return nil }
            defer { g_variant_unref(value) }
            return g_variant_get_boolean(value) != 0
        }
        var idle: Double?
        if flag("IdleHint") == true, let since = g_dbus_proxy_get_cached_property(proxy, "IdleSinceHintMonotonic") {
            let start = g_variant_get_uint64(since)
            g_variant_unref(since)
            if start > 0 { idle = (Double(g_get_monotonic_time()) - Double(start)) / 1_000_000 }
        }
        let activity = MacActivity(displayAsleep: flag("Active") == false, screenLocked: flag("LockedHint") == true, idleSeconds: idle)
        return activity.inUse(idleMinutes: linuxSettingsStore().load().effectiveMacIdleMinutes)
    }
}

@MainActor
extension AppController {
    var heldQuestions: HeldQuestions? { store.heldQuestions }

    func openAgentAsk(_ ask: PendingAsk, target: String?, window: String?,
                      placement: ControlAskPlacement, token: String?) -> ControlResponse {
        switch resolveSessionResponse(target) {
        case .failure(let response): return response
        case .success(let id):
            guard let session = store.session(withID: id) else { return err("no such session") }
            switch session.panePlacement(placement.pane, paneID: placement.paneID, requireVisible: false,
                                         invalidPaneError: "ask pane must be left or right") {
            case .rejected(let response): return response
            case .resolved(let identity, let pane):
                let opened = store.openAgentAsk(ask, in: session, pane: identity ?? session.paneIdentity, token: token, window: windowID)
                return timedInteraction(opened.response(ask, pane: pane), deadline: ask.deadline) { [weak self] in
                    _ = self?.cancelAsk(ask.id, window: nil)
                }
            }
        }
    }
}

@MainActor
extension ControlServer {
    var phoneAppearance: PresentationAppearance {
        let settings = linuxSettingsStore().load()
        guard settings.phonesUseTheme == true else { return .empty }
        let app = GhosttyApp.shared
        return PresentationAppearance(foreground: app.currentThemeForegroundHex, background: app.currentThemeBackgroundHex,
                                      cursor: app.terminalCursor.color, palette: Array(app.currentThemePalette.prefix(16)),
                                      cursorStyle: app.terminalCursor.style, cursorBlink: app.terminalCursor.blink)
    }

    func attachPhoneHost(_ store: AppStore) {
        _ = LinuxDesktopActivity.shared
        store.heldQuestions = heldBook
        store.mayHoldQuestion = { [weak self] session, pane in self?.mayHold(session, pane: pane) == true }
        store.phonePush = phonePush
        presentationHub.publishAppearance(phoneAppearance)
        guard heldBook.onChange == nil else { return }
        heldBook.onChange = { [weak self] in
            guard let self else { return }
            originCatalogs.values.forEach { $0.activityPublisher.markDirty() }
            presentationHub.publishHeld(heldBook.heldPanes)
            scheduleHeldSweep()
        }
        presentationHub.onHandBack = { [weak self] _, pane in self?.heldBook.handBack(pane: pane) }
    }

    private var away: Bool { !LinuxDesktopActivity.shared.inUse && presentationHub.viewerInUse() != true }

    private func mayHold(_ session: Session, pane: UUID) -> Bool {
        guard away, !presentationHub.viewed(session: session.id, pane: pane),
              let window = gLibrary.windowID(forSession: session.id),
              (try? gLibrary.originCatalogStore(window: window.uuidString, liveActive: originVersions.live == true).get()) != nil else { return false }
        return AuthorizedPhones.anyPaired(file: HostIdentity.current().defaultKeysFile)
    }

    private func scheduleHeldSweep() {
        guard heldSweep == nil, !heldBook.held.isEmpty else { return }
        heldSweep = MainTimer.schedule(after: 2) { [weak self] in
            guard let self else { return }
            heldSweep = nil
            heldBook.sweep()
            for hold in heldBook.held {
                if let row = gLibrary.store(forSession: hold.session)?.session(withID: hold.session), mayHold(row, pane: hold.pane) { continue }
                heldBook.cancel(hold.ask.id)
            }
            scheduleHeldSweep()
        }
    }

    func makePhonePush() -> PhonePush {
        let push = PhonePush(book: PhonePushBook(stateDirectory: linuxStateDirectory().path),
                             phones: AuthorizedPhones(file: HostIdentity.current().defaultKeysFile),
                             hostName: ProcessInfo.processInfo.hostName, send: PhonePushRelay.sender())
        push.held = heldBook
        push.away = { [weak self] in self?.away == true }
        push.windowOf = { gLibrary.windowID(forSession: $0) }
        push.immediatePaneQuiet = { [weak self] id, pane in
            guard let row = gLibrary.store(forSession: id)?.session(withID: id) else { return false }
            return self?.mayHold(row, pane: pane) == true
        }
        return push
    }
}

extension GhosttyApp {
    func resolvePhoneCursor(_ config: ghostty_config_t, settings: AppSettings, lines: [String]) {
        // The FFI cannot return cursor-color when the value is a cell color. Mirror the loaded layers.
        let pairs = GhosttyConfigTheme.fileSettings(settings) + GhosttyConfigText.keyValues(in: lines.joined(separator: "\n"))
        let raw = GhosttyConfigText.lastSetting(of: "cursor-color", in: pairs, parse: { $0 }).over(.unset)
        let color = raw.flatMap { ["cell-background", "cell-foreground"].contains($0) ? nil : $0 }
        var style: UnsafePointer<CChar>?
        var blink = false
        let hasStyle = "cursor-style".withCString { ghostty_config_get(config, &style, $0, UInt(strlen($0))) }
        let hasBlink = "cursor-style-blink".withCString { ghostty_config_get(config, &blink, $0, UInt(strlen($0))) }
        terminalCursor = (color, hasStyle ? style.map { String(cString: $0) } : nil, hasBlink ? blink : nil)
    }
}
