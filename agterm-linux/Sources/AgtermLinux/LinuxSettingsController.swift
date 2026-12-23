import CGtk
import Foundation
import agtermCore

extension AppSettings {
    mutating func setInterfaceElementVisible(_ element: InterfaceElement, visible: Bool) {
        let key = element.hiddenByDefault ? \AppSettings.shownInterfaceElements : \AppSettings.hiddenInterfaceElements
        var overrides = Set(self[keyPath: key] ?? [])
        if visible == element.hiddenByDefault {
            overrides.insert(element.rawValue)
        } else {
            overrides.remove(element.rawValue)
        }
        self[keyPath: key] = overrides.isEmpty ? nil : overrides.sorted()
    }
}

@MainActor func synchronizeLiveColorScheme(_ side: LinuxAppearanceSide) {
    GhosttyApp.shared.applyColorScheme(side)
    for controller in gWindows.values {
        for surface in controller.configurableSurfaces {
            surface.applyColorScheme(side)
        }
    }
}

/// Status color and shape ride inline Pango markup on each live glyph, so an appearance change reaches
/// them only through a sync — whose tail repaints the dashboard tiles and the attention picker too.
@MainActor private func refreshLiveStatusGlyphs() {
    for controller in gWindows.values { controller.syncSidebar() }
    // Refresh the phone projection once per settings change, avoiding a file read per active row.
    gControlServer.catalogStatusSettings = linuxSettingsStore().load()
    for catalog in gControlServer.originCatalogs.values { catalog.activityPublisher.markDirty() }
}

@MainActor
extension AppController {
    @discardableResult
    func applySettings(
        _ settings: AppSettings,
        preserveSessionConfig: Bool = false,
        appearanceSide: LinuxAppearanceSide? = nil
    ) -> Bool {
        let side = appearanceSide ?? LinuxAppearanceSide(isDark: Self.systemIsDark)
        let lines = Self.ghosttyLines(for: settings, isDark: side.isDark)
        guard let config = GhosttyApp.shared.buildConfig(extraLines: lines) else { return false }
        let chromeColors = GhosttyConfigTheme.colors(from: config)
        GhosttyApp.shared.currentThemeBackgroundHex = chromeColors.background
        GhosttyApp.shared.currentThemeForegroundHex = chromeColors.foreground
        GhosttyApp.shared.currentThemePalette = GhosttyConfigTheme.palette(from: config)
        GhosttyApp.shared.resolvePhoneCursor(config, settings: settings, lines: lines)
        gControlServer.presentationHub.publishAppearance(gControlServer.phoneAppearance)
        synchronizeLiveColorScheme(side)
        // The app-level update is the single base application: pinned libghostty propagates it to
        // every surface. Each surface then reasserts only its own overlay/zoom state.
        let windowOpacity = settings.backgroundOpacity ?? 1
        GhosttyConfigApplyPolicy.apply(
            surfacesByWindow: gWindows.values.map { $0.configurableSurfaces },
            preserveSessionConfig: preserveSessionConfig,
            updateAppBaseConfig: { GhosttyApp.shared.updateConfig(config) },
            reassertState: { surface, state in
                switch state {
                case .sessionOverlay:
                    surface.reapplySessionConfigIfNeeded(
                        windowOpacity: windowOpacity, settings: settings)
                case .watermarkOnly:
                    surface.reapplyWatermarkIfNeeded(
                        windowOpacity: windowOpacity, settings: settings)
                }
            })
        ghostty_config_free(config)

        let activeTheme = settings.activeTheme(isDark: side.isDark)
        for controller in gWindows.values {
            for surface in controller.configurableSurfaces {
                surface.queueRender()
            }
            if !GhosttyApp.shared.progressStyle { controller.store.clearAllProgress(reason: .disabled) }
            controller.applyWindowThemeColors(for: activeTheme, resolvedColors: chromeColors)
            controller.updateAllPaneDimming(windowOpacity: settings.backgroundOpacity ?? 1)
        }
        LinuxHtmlOverlayRegistry.shared.refreshThemes()
        recordAppliedColorSchemeSide(side)
        return true
    }

    /// Automatic appearance reconciliation restores complete per-session overlays.
    /// Explicit config reload stays watermark-only.
    func reloadConfigForAppearanceChange(_ side: LinuxAppearanceSide) -> Bool {
        applySettings(
            linuxSettingsStore().load(), preserveSessionConfig: true, appearanceSide: side)
    }

    @discardableResult
    func savePreferences(_ settings: AppSettings) -> Bool {
        do {
            try linuxSettingsStore().save(settings)
            return true
        } catch {
            let message = LinuxSettingsStore.failure(error, saving: "preferences")
            if let settingsDialog {
                adw_preferences_dialog_add_toast(cast(settingsDialog), adw_toast_new(message))
            } else {
                showToast(message)
            }
            return false
        }
    }

    func persist<V>(_ keyPath: WritableKeyPath<AppSettings, V>, _ value: V) {
        var settings = linuxSettingsStore().load()
        settings[keyPath: keyPath] = value
        savePreferences(settings)
    }

    func setToolbarModeAtIndex(_ index: Int) {
        let mode: ToolbarMode = index == 0 ? .normal : (index == 2 ? .hidden : .compact)
        var settings = linuxSettingsStore().load()
        settings.toolbarMode = mode == .compact ? nil : mode.rawValue
        settings.compactToolbar = nil
        guard savePreferences(settings) else { return }
        for controller in gWindows.values { controller.applyToolbarMode() }
    }

    func setRestoreModeAtIndex(_ index: Int, row: OpaquePointer?) {
        guard (0...2).contains(index) else { return }
        let mode: RestoreMode = index == 1 ? .rerun : (index == 2 ? .live : .none)
        let recovering = !linuxSettingsStore().loadChecked().restoreModeKnown
        let result = setRestoreMode(mode)
        if !result.ok, let dialog = settingsDialog {
            if recovering { adw_combo_row_set_selected(cast(row), 3) }
            adw_preferences_dialog_add_toast(cast(dialog), adw_toast_new("Could not save the restore mode"))
        } else if recovering, let dialog = settingsDialog {
            MainTimer.schedule(after: 0) { [weak self] in
                guard let self, settingsDialog == dialog, gWindows[windowID] === self else { return }
                rebuildSettings(page: .general)
            }
        }
    }
    func setConfirmCloseSession(_ enabled: Bool) { persist(\.confirmCloseSession, enabled ? true : nil) }
    func setConfirmQuit(_ enabled: Bool) { persist(\.confirmQuit, enabled ? nil : false) }
    func setCloseGraceUndo(_ enabled: Bool) { persist(\.closeGraceUndoEnabled, enabled ? nil : false) }
    func setNotificationsEnabled(_ enabled: Bool) { persist(\.notificationsEnabled, enabled ? nil : false) }

    func setNotificationBadge(_ enabled: Bool) {
        persist(\.notificationBadgeEnabled, enabled ? nil : false)
        for controller in gWindows.values {
            controller.syncSidebar()
        }
    }

    func setAttentionButtonEnabled(_ enabled: Bool) {
        persist(\.attentionButtonEnabled, enabled ? true : nil)
        for controller in gWindows.values {
            controller.updateAttentionButton()
            controller.applyInterfaceElements()
        }
    }

    func setInterfaceElementVisible(_ element: InterfaceElement, visible: Bool) {
        var settings = linuxSettingsStore().load()
        settings.setInterfaceElementVisible(element, visible: visible)
        guard savePreferences(settings) else { return }
        for controller in gWindows.values {
            controller.applyInterfaceElements(settings: settings)
            controller.syncSidebar()
        }
    }

    func setAutoHideInactiveSidebars(_ enabled: Bool) {
        persist(\.autoHideSidebarInactiveWindows, enabled ? true : nil)
        if enabled { applyInactiveWindowSidebarHidingIfEnabled() }
    }

    func setWorkspaceRowClickExpands(_ enabled: Bool) {
        persist(\.workspaceRowClickExpands, enabled ? nil : false)
    }

    func applyInactiveWindowSidebarHidingIfEnabled() {
        guard linuxSettingsStore().load().autoHideSidebarInactiveWindows == true else { return }
        library.applyInactiveWindowSidebarHiding()
        for controller in gWindows.values { controller.applySidebarVisibility() }
    }

    func applyInterfaceElements(settings: AppSettings? = nil) {
        let settings = settings ?? linuxSettingsStore().load()
        let hidden = settings.resolvedHiddenInterfaceElements
        for (element, widget) in interfaceWidgets {
            gtk_widget_set_visible(W(widget), hidden.contains(element) ? 0 : 1)
        }
        store.snoozeWakeDefault = settings.effectiveSnoozeWakeMode
        let countA = (hidden.contains(.recentSessions) ? 0 : 1) + (hidden.contains(.snoozed) ? 0 : 1)
            + ((settings.attentionButtonEnabled ?? false) ? 1 : 0)
        let countB = (hidden.contains(.scratch) ? 0 : 1) + (hidden.contains(.split) ? 0 : 1)
            + (hidden.contains(.overlayToggle) ? 0 : 1)
        let countC = (hidden.contains(.dashboard) ? 0 : 1) + (hidden.contains(.quickTerminal) ? 0 : 1)
        let dividers = InterfaceElement.titlebarGroupDividers(countA: countA, countB: countB, countC: countC)
        gtk_widget_set_visible(W(titlebarDividerAfterA), dividers.afterA ? 1 : 0)
        gtk_widget_set_visible(W(titlebarDividerAfterB), dividers.afterB ? 1 : 0)
        let footerVisible = !hidden.isSuperset(
            of: [.newWorkspace, .newSession, .flaggedView, .focusFilter])
        gtk_widget_set_visible(W(bottomBar), footerVisible ? 1 : 0)
        updateTitle()
        LinuxHtmlOverlayRegistry.shared.refreshChrome()
    }

    func setNewSessionDirectoryAtIndex(_ index: Int) {
        let mode: AppSettings.NewSessionDirectory = index == 1 ? .currentSession : (index == 2 ? .custom : .home)
        persist(\.newSessionDirectory, mode == .home ? nil : mode.rawValue)
    }

    func setNewSessionCustomDirectory(_ path: String) {
        let value = path.trimmingCharacters(in: .whitespacesAndNewlines)
        persist(\.newSessionCustomDirectory, value.isEmpty ? nil : value)
        if let row = settingsCustomDirectoryRow {
            (value.isEmpty ? "Not set" : value).withCString { adw_action_row_set_subtitle(cast(row), $0) }
        }
    }

    func setRightClickPaste(_ enabled: Bool) {
        persist(\.rightClickPaste, enabled ? nil : false)
        reloadConfig()
    }

    func setScrollSpeed(_ value: Double) {
        persist(\.mouseScrollMultiplier, value == 3 ? nil : value)
        reloadConfig()
    }

    func setInheritGlobalGhosttyConfig(_ enabled: Bool) {
        persist(\.inheritGlobalGhosttyConfig, enabled ? true : nil)
        reloadConfig()
    }

    func setConfigDirectory(_ path: String?) {
        let value = path?.trimmingCharacters(in: .whitespacesAndNewlines)
        persist(\.configDirectory, value?.isEmpty == false ? value : nil)
        ensureStarterFiles()
        // Through the seam, not a hand-written `gWindows` loop: a new config directory means a DIFFERENT
        // keymap.conf, so every window must re-parse. The old loop bannered errors once PER WINDOW (each
        // `reloadKeymapDiagnostics()` toasted its own count); this reports at most once, in this window.
        // Do NOT read that banner as this path's user-visible reporting: an AdwToast lands on the window
        // CONTENT, under the Settings dialog the user is still in. What they actually read is the Key
        // Mapping page's Diagnostics group, which the caller rebuilds right after with the per-line detail.
        reloadKeymapAllWindows(reportingIn: self)
        reloadConfig()
    }

    func setFontSize(_ value: Double) {
        persist(\.fontSize, value == 13 ? nil : value)
        reloadConfig()
        library.resetSessionFontSizesAllWindows()
    }

    func setCursorStyleAtIndex(_ index: Int) {
        let styles = AppSettings.CursorStyle.allCases
        let value = index == 0 ? nil : styles.indices.contains(index - 1) ? styles[index - 1].rawValue : nil
        persist(\.cursorStyle, value)
        reloadConfig()
    }

    func setCursorBlinkAtIndex(_ index: Int) {
        let value: Bool? = index == 1 ? true : (index == 2 ? false : nil)
        persist(\.cursorBlink, value)
        reloadConfig()
    }

    func setFontFamilyAtIndex(_ index: Int) {
        let fonts = monospaceFonts()
        let value = index == 0 ? nil : fonts.indices.contains(index - 1) ? fonts[index - 1] : nil
        persist(\.fontFamily, value)
        reloadConfig()
    }

    func applyThemeAtIndex(_ index: Int) {
        let themes = Self.bundledThemes()
        var settings = linuxSettingsStore().load()
        let following = settings.followSystemAppearance == true
        let value = following
            ? (themes.indices.contains(index) ? themes[index] : nil)
            : (index == 0 ? nil : (themes.indices.contains(index - 1) ? themes[index - 1] : nil))
        if following {
            if Self.systemIsDark { settings.darkTheme = value } else { settings.theme = value }
        } else {
            settings.theme = value
            settings.darkTheme = nil
            settings.followSystemAppearance = nil
        }
        guard savePreferences(settings) else { return }
        applySettings(settings)
    }

    func setAlternateThemeAtIndex(_ index: Int) {
        let themes = Self.bundledThemes()
        guard themes.indices.contains(index) else { return }
        var settings = linuxSettingsStore().load()
        if Self.systemIsDark {
            settings.theme = themes[index]
        } else {
            settings.darkTheme = themes[index]
        }
        settings.followSystemAppearance = true
        guard savePreferences(settings) else { return }
        applySettings(settings)
    }

    func setFollowSystemAppearance(_ enabled: Bool) {
        var settings = linuxSettingsStore().load()
        if enabled {
            let current = settings.theme
            settings.theme = current ?? "Builtin Light"
            settings.darkTheme = settings.darkTheme ?? current ?? AppSettings.defaultTheme
            settings.followSystemAppearance = true
        } else {
            if Self.systemIsDark { settings.theme = settings.darkTheme ?? settings.theme }
            settings.darkTheme = nil
            settings.followSystemAppearance = nil
        }
        guard savePreferences(settings) else { return }
        applySettings(settings)
        rebuildSettings(page: .appearance)
    }

    func setBackgroundOpacity(_ percent: Double) {
        for controller in gWindows.values { controller.cancelPendingBackgroundOpacity() }
        cancelPendingBackgroundOpacity()
        pendingBackgroundOpacity = percent >= 100 ? nil : percent / 100
        backgroundOpacityPending = true
        var settings = linuxSettingsStore().load()
        settings.backgroundOpacity = pendingBackgroundOpacity
        applySettings(settings)
        for controller in gWindows.values { controller.applyWindowTranslucency(settings: settings) }
        if backgroundSettingsSource != 0 { g_source_remove(backgroundSettingsSource) }
        backgroundSettingsSource = g_timeout_add(300, onBackgroundSettingsCommit,
                                                  Unmanaged.passUnretained(self).toOpaque())
    }

    func commitBackgroundOpacity() {
        guard backgroundOpacityPending else { return }
        if backgroundSettingsSource != 0 {
            g_source_remove(backgroundSettingsSource)
            backgroundSettingsSource = 0
        }
        let value = pendingBackgroundOpacity
        persist(\.backgroundOpacity, value)
        pendingBackgroundOpacity = nil
        backgroundOpacityPending = false
        // A different setting may have reloaded the last persisted opacity while this value was debounced.
        // Reapply the committed snapshot so live Ghostty/window composition matches settings.json immediately.
        let settings = linuxSettingsStore().load()
        applySettings(settings)
        for controller in gWindows.values { controller.applyWindowTranslucency(settings: settings) }
    }

    func cancelPendingBackgroundOpacity() {
        if backgroundSettingsSource != 0 {
            g_source_remove(backgroundSettingsSource)
            backgroundSettingsSource = 0
        }
        pendingBackgroundOpacity = nil
        backgroundOpacityPending = false
    }

    func setSidebarTint(_ value: Double) {
        let strength = Int(value)
        persist(\.sidebarBackgroundShift,
                strength == AppSettings.defaultSidebarBackgroundShift ? nil : strength)
        for controller in gWindows.values { controller.applySidebarThemeColor() }
    }

    func setCornerStyleAtIndex(_ index: Int) {
        let styles = CornerStyle.allCases
        guard styles.indices.contains(index) else { return }
        persist(\.cornerStyle, styles[index] == .rounded ? nil : styles[index].rawValue)
        for controller in gWindows.values { controller.applySidebarThemeColor() }
    }

    func setSidebarFontSize(_ value: Double) {
        let size = AppSettings.clampSidebarFontSize(value)
        persist(\.sidebarFontSize, size == AppSettings.defaultSidebarFontSize ? nil : size)
        for controller in gWindows.values {
            controller.applySidebarFontSize()
            controller.syncSidebar(force: true)
        }
    }

    func setInterfaceFontSize(_ value: Double) {
        let size = AppSettings.clampInterfaceFontSize(value)
        persist(\.interfaceFontSize, size == AppSettings.defaultInterfaceFontSize ? nil : size)
        for controller in gWindows.values { controller.applyInterfaceFontSize() }
    }

    func setQuickTerminalSizeAtIndex(_ index: Int) {
        let choices = QuickTerminalMetrics.sizePercentChoices
        let value = index == 0 ? nil : choices.indices.contains(index - 1) ? choices[index - 1] : nil
        persist(\.quickTerminalSizePercent, value)
        for controller in gWindows.values {
            if let frame = controller.quickFrame { gtk_widget_queue_allocate(W(frame)) }
        }
    }

    func setInactivePaneMute(_ value: Double) {
        let strength = Int(value)
        persist(\.inactivePaneMuteStrength,
                strength == AppSettings.defaultInactivePaneMuteStrength ? nil : strength)
        for controller in gWindows.values { controller.updateAllPaneDimming() }
    }

    enum StatusColorKind { case active, blocked, completed }

    func setStatusColor(_ kind: StatusColorKind, fromButton button: OpaquePointer?) {
        guard let button, let rgba = gtk_color_dialog_button_get_rgba(button) else { return }
        let hex = String(format: "#%02X%02X%02X", Int((rgba.pointee.red * 255).rounded()),
                         Int((rgba.pointee.green * 255).rounded()), Int((rgba.pointee.blue * 255).rounded()))
        switch kind {
        case .active: persist(\.activeStatusColorHex, hex)
        case .blocked: persist(\.blockedStatusColorHex, hex)
        case .completed: persist(\.completedStatusColorHex, hex)
        }
        refreshLiveStatusGlyphs()
    }

    func setStatusShape(_ kind: StatusColorKind, at index: Int) {
        let shapes = StatusShape.allCases
        guard shapes.indices.contains(index) else { return }
        let value = shapes[index] == .circle ? nil : shapes[index].rawValue
        switch kind {
        case .active: persist(\.activeStatusShape, value)
        case .blocked: persist(\.blockedStatusShape, value)
        case .completed: persist(\.completedStatusShape, value)
        }
        refreshLiveStatusGlyphs()
    }

    func setBlockedSoundAtIndex(_ index: Int) {
        let value: String? = index == 0 ? nil : "Desktop Bell"
        persist(\.blockedStatusSoundName, value)
        if let value { StatusSoundPlayer.shared.play(value) }
    }

    func setStatusResetAtIndex(_ index: Int) {
        let modes = StatusReset.allCases
        guard modes.indices.contains(index) else { return }
        let mode = modes[index]
        persist(\.statusReset, mode == .firstKey ? nil : mode.rawValue)
    }

    func setAutoFollowAtIndex(_ index: Int) {
        let values = AppSettings.AutoFollowAttention.allCases
        guard values.indices.contains(index) else { return }
        let value = values[index]
        persist(\.autoFollowAttention, value == .off ? nil : value.rawValue)
        for controller in gWindows.values { controller.applyAutoFollowSettings() }
        if let row = settingsAutoFollowAwayRow { gtk_widget_set_sensitive(W(row), value == .off ? 0 : 1) }
    }

    func setAutoFollowAwayFromRunning(_ enabled: Bool) {
        persist(\.autoFollowStayOnActive, enabled ? nil : true)
        for controller in gWindows.values { controller.applyAutoFollowSettings() }
    }

    func applyAutoFollowSettings() {
        let settings = linuxSettingsStore().load()
        let timeout = AppSettings.AutoFollowAttention(tolerant: settings.autoFollowAttention).timeout
        let stayOnActive = settings.autoFollowStayOnActive ?? false
        // Keep the upstream DispatchQueue timer disabled under GTK. Linux owns the equivalent GLib
        // runtime, while AppStore.noteUserActivity still supplies the shared control API's idle metric.
        store.attentionIncludesActive = settings.attentionIncludesActive ?? false
        store.attentionNavigationAcrossWindows = settings.attentionNavigationAcrossWindows ?? false
        library.setFlaggedLayout(settings.effectiveFlaggedViewLayout)
        store.setAutoFollow(timeout: nil, stayOnActive: stayOnActive)
        autoFollowCoordinator.configure(timeout: timeout, stayOnActive: stayOnActive)
    }

    func resetTerminalAppearance() {
        var settings = linuxSettingsStore().load()
        settings.fontFamily = nil
        settings.fontSize = nil
        settings.cursorStyle = nil
        settings.cursorBlink = nil
        settings.theme = AppSettings.defaultTheme
        settings.darkTheme = nil
        settings.followSystemAppearance = nil
        guard savePreferences(settings) else { return }
        reloadConfig()
        library.resetSessionFontSizesAllWindows()
        rebuildSettings(page: .appearance)
    }

    func resetWindowAppearance() {
        for controller in gWindows.values { controller.cancelPendingBackgroundOpacity() }
        cancelPendingBackgroundOpacity()
        var settings = linuxSettingsStore().load()
        settings.toolbarMode = nil
        settings.compactToolbar = nil
        settings.backgroundOpacity = nil
        settings.sidebarBackgroundShift = nil
        settings.sidebarFontSize = nil
        settings.sidebarDensity = nil
        settings.sidebarWorkspaceWeight = nil
        settings.cornerStyle = nil
        settings.interfaceFontSize = nil
        settings.inactivePaneMuteStrength = nil
        settings.quickTerminalSizePercent = nil
        guard savePreferences(settings) else { return }
        reloadConfig()
        for controller in gWindows.values {
            controller.applyToolbarMode()
            controller.applyWindowTranslucency()
            controller.applySidebarFontSize()
            controller.applyInterfaceFontSize()
            controller.updateAllPaneDimming()
            controller.syncSidebar(force: true)
        }
        rebuildSettings(page: .appearance)
    }

    func resetAgentStatus() {
        var settings = linuxSettingsStore().load()
        settings.activeStatusColorHex = nil
        settings.blockedStatusColorHex = nil
        settings.completedStatusColorHex = nil
        settings.activeStatusShape = nil
        settings.blockedStatusShape = nil
        settings.completedStatusShape = nil
        settings.blockedStatusSoundName = nil
        settings.statusReset = nil
        guard savePreferences(settings) else { return }
        refreshLiveStatusGlyphs()
        rebuildSettings(page: .agentStatus)
    }
}

private let onBackgroundSettingsCommit: @MainActor @convention(c) (gpointer?) -> gboolean = { data in
    guard let data else { return 0 }
    MainActor.assumeIsolated {
        let controller = Unmanaged<AppController>.fromOpaque(data).takeUnretainedValue()
        controller.backgroundSettingsSource = 0
        controller.commitBackgroundOpacity()
    }
    return 0
}
