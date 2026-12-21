// agterm-linux entry point: an Adwaita application whose window is built by
// AppController (workspace -> session sidebar + a stable GtkOverlay terminal deck driven
// by agtermCore's AppStore).
import CGtk
import Foundation
import agtermCore

/// Generic GObject pointer cast: some GTK/Adw types import as distinct typed
/// pointers; all are layout-compatible, so reinterpret the stored handle.
@inline(__always) func cast<T>(_ p: OpaquePointer?) -> UnsafeMutablePointer<T>? { p.map { UnsafeMutablePointer($0) } }

/// The one process-wide capture of the pre-launch GDK environment; every child-spawning path reads the
/// restore back out through it. A global `let` is load-bearing, not incidental: Swift initializes it
/// lazily on first read and never again, and that first read is in `main()` BEFORE its own `setenv`, so
/// the capture cannot observe an environment agterm already mutated.
let gdkEnvironment = LinuxGdkPolicy.PreLaunchEnvironment(
    gtkMajor: Int(gtk_get_major_version()),
    gtkMinor: Int(gtk_get_minor_version()),
    environment: ProcessInfo.processInfo.environment)

@main
struct AgtermApp {
    static func main() {
        // GDK parses these once, while GTK initializes, and ignores them afterwards — so this block stays
        // the FIRST thing `main()` does, and any future GTK-init call (an `adw_init()`, say) goes BELOW
        // it. Anything that opens a display above here turns the assignment into a silent no-op. The two
        // version getters inside `gdkEnvironment` are the only GTK calls allowed above the `setenv`: they
        // report the linked library's version, initializing nothing.
        for assignment in gdkEnvironment.assignments {
            let applied = setenv(assignment.name, assignment.value, 1) == 0
            let line = LinuxGdkPolicy.assignmentLogLine(assignment, applied: applied)
            FileHandle.standardError.write(Data((line + "\n").utf8))
        }
        AppImageChildEnvironment.sanitizeCurrentProcess()
        #if DEBUG
        if let state = DebugStateDirectory.adopted(environment: ProcessInfo.processInfo.environment,
                                                    liveDirectory: PersistenceStore.defaultDirectory) {
            setenv(DebugStateDirectory.environmentKey, state, 1)
        }
        #endif
        // Both resource environment writes and libghostty's locale setup must finish before GTK
        // starts worker threads that read the process environment.
        GhosttyApp.shared.initializeRuntime()
        LinuxLaunchTrace.mark("runtime ready")
        // AGTERM_APP_ID overrides the GApplication id so a dev/test instance registers separately on
        // the session bus and runs ALONGSIDE a deployed one (the Linux analogue of the macOS .debug
        // bundle id) instead of forwarding its launch to the running instance.
        let appID = ProcessInfo.processInfo.environment["AGTERM_APP_ID"] ?? LinuxAppMetadata.applicationID
        // HANDLES_COMMAND_LINE forwards both freedesktop Desktop Entry Actions and ordinary path launches
        // to the primary instance. HANDLES_OPEN remains set because the command-line adapter deliberately
        // calls g_application_open(), preserving the existing open-signal path and relative-path semantics.
        let flags = GApplicationFlags(rawValue: (1 << 2) | (1 << 3))
        let app = OpaquePointer(adw_application_new(appID, flags))
        connect(app, "activate", unsafeBitCast(onActivate, to: GCallback.self), nil)
        connect(app, "open", unsafeBitCast(onOpen, to: GCallback.self), nil)
        connect(app, "command-line", unsafeBitCast(onCommandLine, to: GCallback.self), nil)
        connect(app, "shutdown", unsafeBitCast(onShutdown, to: GCallback.self), nil)
        LinuxLaunchTrace.mark("entering application main loop")
        let status = g_application_run(GAPP(app), CommandLine.argc, CommandLine.unsafeArgv)
        exit(status)
    }
}

private let onActivate: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { app, _ in
    MainActor.assumeIsolated { activateApplication(app) }
}

private let onCommandLine: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> gint = { app, commandLine, _ in
    MainActor.assumeIsolated {
        handleApplicationCommandLine(app: app, commandLine: commandLine)
    }
}

/// Classifies the invocation in the primary process, then reuses GApplication's existing activate/open
/// signals so a cold launcher action and a warm second process take exactly the same setup path.
@MainActor private func handleApplicationCommandLine(
    app: OpaquePointer?, commandLine: OpaquePointer?
) -> gint {
    guard let commandLine else { return 2 }
    let cmd = UnsafeMutablePointer<GApplicationCommandLine>(commandLine)
    var argc: gint = 0
    guard let argv = g_application_command_line_get_arguments(cmd, &argc) else { return 2 }
    defer { g_strfreev(argv) }
    let arguments = (1..<Int(argc)).compactMap { index in
        argv[index].map { String(cString: $0) }
    }

    switch LinuxApplicationInvocation.parse(arguments: arguments) {
    case .activate:
        g_application_activate(GAPP(app))
    case .open(let paths):
        var files = paths.map { path in
            path.withCString { g_application_command_line_create_file_for_arg(cmd, $0) }
        }
        defer {
            files.compactMap { $0 }.forEach { g_object_unref(UnsafeMutableRawPointer($0)) }
        }
        files.withUnsafeMutableBufferPointer { buffer in
            g_application_open(GAPP(app), buffer.baseAddress, gint(buffer.count), "")
        }
    case .desktopAction(let action):
        dispatchDesktopAction(action, app: app)
    case .invalid(let message):
        (message + "\n").withCString { g_application_command_line_printerr_literal(cmd, $0) }
        return 2
    }
    return 0
}

/// Boots a cold primary instance, then sends one static launcher action to the frontmost live window.
/// A warm blocked action deliberately does not activate/present the window: doing that before the
/// window-scoped modal check would steal focus from its pending picker even though the action is inert.
@MainActor private func dispatchDesktopAction(_ action: LinuxDesktopAction, app: OpaquePointer?) {
    if gLibrary == nil { activateApplication(app) }
    guard let id = gLibrary.frontmostWindowID ?? gLibrary.windows.first?.id,
          let controller = gWindows[id] else { return }
    controller.performDesktopAction(action)
}

@MainActor extension AppController {
    /// Central invocation point for every freedesktop action. Dynamic session identities stay in the GTK
    /// recent/attention palettes because Desktop Entry Actions themselves are static.
    func performDesktopAction(_ action: LinuxDesktopAction) {
        let context = LinuxDesktopActionContext(
            terminalZoomActive: terminalZoom.target != nil,
            dashboardOpen: dashboard.isOpen,
            pickerActive: pickController.pending != nil
        )
        guard action.isEnabled(in: context) else { return }
        if action != .newWindow { gtk_window_present(WIN(windowPointer)) }

        switch action {
        case .newSession:
            newSession()
        case .newWindow:
            openNewWindow()
        case .quickTerminal:
            toggleQuick()
        case .dashboard:
            toggleDashboard()
        case .recentSessions:
            showRecentPalette()
        case .attention:
            guard !store.attentionSessions.isEmpty else { return }
            showAttentionPalette()
        }
    }
}

/// The `open` signal (G_APPLICATION_HANDLES_OPEN): `agterm-linux <dir> [<dir>…]` — first launch OR a
/// second launch forwarded to the running single instance — opens a session per path in the frontmost
/// window (a file arg → its parent dir), then raises that window. Routes through the SAME setup as
/// activate, so a cold `agterm-linux <dir>` boots the app and lands in the directory.
private let onOpen: @MainActor @convention(c) (OpaquePointer?, UnsafeMutablePointer<OpaquePointer?>?, gint, UnsafePointer<CChar>?, gpointer?) -> Void = { app, files, nFiles, _, _ in
    MainActor.assumeIsolated {
        activateApplication(app)   // ensure setup + a window (or raise the already-running instance)
        guard let files, nFiles > 0,
              let id = gLibrary.frontmostWindowID ?? gLibrary.windows.first?.id,
              let ctl = gWindows[id] else { return }
        var linkedSession: UUID?
        for i in 0..<Int(nFiles) {
            if let file = files[i], let raw = g_file_get_uri(file) {
                let uri = String(cString: raw)
                g_free(raw)
                if uri.lowercased().hasPrefix("agterm:") {
                    if let session = LinkPolicy.sessionLink(uri) { linkedSession = session }
                    continue
                }
            }
            guard let f = files[i], let cpath = g_file_get_path(f) else { continue }
            let path = String(cString: cpath); g_free(cpath)
            var isDir: ObjCBool = false
            let exists = FileManager.default.fileExists(atPath: path, isDirectory: &isDir)
            let cwd = (exists && isDir.boolValue) ? path : (path as NSString).deletingLastPathComponent
            ctl.createSessionInDirectory(cwd)
        }
        gtk_window_present(WIN(ctl.windowPointer))
        if let linkedSession { LinuxSessionLinkHandoff.queue(linkedSession) }
    }
}

/// First-time application setup (idempotent — a second activate/open raises the frontmost instead): the
/// reveal action, the WindowLibrary, the starter config files, app CSS/icons, the control server, the
/// quit-signal handlers, the color-scheme tracker, saved windows, then appearance reconciliation.
/// Shared by `activate`+`open`.
@MainActor var gStateDirectoryLock: StateDirectoryLock?

@MainActor func activateApplication(_ app: OpaquePointer?) {
    // A second launch (or any re-activate) of the single-instance GApplication fires activate again:
    // raise the frontmost window instead of no-op'ing, so launching agterm while it runs focuses it.
    if gLibrary != nil {
        let id = gLibrary.frontmostWindowID ?? gLibrary.windows.first?.id
        if let id, let ctl = gWindows[id] { gtk_window_present(WIN(ctl.windowPointer)) }
        return
    }
    gApp = app
    LinuxLaunchTrace.mark("activation begin")
    // Route every deferred main-actor job (MainTimer) through g_timeout_add BEFORE any store or
    // controller exists — see `agterm-linux/docs/main-loop.md`.
    installGLibMainTimer()
    LinuxHtmlOverlayRegistry.shared.install()
    let stateDirectory = linuxStateDirectory()
    switch StateDirectoryLock.acquire(directory: stateDirectory) {
    case .owned(let lock): gStateDirectoryLock = lock
    case .heldByAnother:
        FileHandle.standardError.write(Data("agterm: this state directory is already in use\n".utf8))
        exit(1)
    case .unavailable(let reason):
        FileHandle.standardError.write(Data(("agterm: " + reason + "\n").utf8))
        exit(1)
    }
    let settingsStore = linuxSettingsStore()
    let (currentSettings, restoreModeKnown) = settingsStore.loadChecked()
    if !restoreModeKnown {
        let message = "agterm: cannot determine restore mode. Repair settings.json or choose a restore mode before saving preferences.\n"
        FileHandle.standardError.write(Data(message.utf8))
    }
    let welcomeDue = FirstRunWelcome.isDue(
        welcomeShown: currentSettings.welcomeShown,
        hasPriorState: FirstRunWelcome.hasPriorState(in: stateDirectory))
    let appearanceSide = LinuxAppearanceSide(isDark: AppController.systemIsDark)
    GhosttyApp.shared.start(appearanceSide: appearanceSide)
    let restoreDecision = currentSettings.effectiveRestoreMode.launchDecision(
        liveUnavailableReason: LinuxZmxLaunch.liveUnavailableReason(), modeKnown: restoreModeKnown
    )
    gRestoreLaunchDecision = restoreDecision
    let zmxPath = LinuxZmxLaunch.executablePath()
    let zmxClient = FileManager.default.isExecutableFile(atPath: zmxPath)
        ? LinuxZmxClient(
            executablePath: zmxPath,
            socketDirectory: ZmxSupport.socketDirectory(forStateDirectory: stateDirectory.path), sweeper: LinuxProcessSweeper()
        ) : nil
    gZmxClient = zmxClient
    LinuxRemoteLinkObserver.shared.install()
    gZmxForegroundResolver = zmxClient.map { LinuxZmxForegroundResolver(client: $0) }
    // The notification click-to-reveal target: an `app.reveal` action carrying a session-id string.
    let revealAction = g_simple_action_new("reveal", g_variant_type_new("s"))
    connect(revealAction, "activate", unsafeBitCast(onRevealAction as @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void, to: GCallback.self))
    g_action_map_add_action(app, revealAction)
    gLibrary = WindowLibrary(
        directory: stateDirectory,
        paneFinalizer: { identities in
            _ = zmxClient?.kill(paneIdentities: identities)
        },
        launchInventorySink: { identities in
            gZmxRunningNames = zmxClient?.reap(
                knownPaneIdentities: identities,
                launchDecision: restoreDecision
            ).runningNames
        },
        launchPaneDrop: { identities in identities.forEach(gSpawnRegistry.pacer.discard) },
        daemonProbe: restoreDecision.active == .live ? zmxClient.map { client in
            { LinuxZmxDaemonForeground.probe(directory: client.socketDirectory, pane: $0) }
        } : nil,
        defaultSessionCwd: ConfigPaths.defaultNewSessionCwd(),
        flaggedLayout: currentSettings.effectiveFlaggedViewLayout
    )
    // The launch inventory has reaped stale daemons. Match saved completions before exposing the tree.
    gLibrary.settleRestoredCompletions()
    AskRegistry.shared.resolveOwner = { owner in
        switch owner {
        case .window(let id): PickRegistry.shared.controller(for: id)?.pendingAsk
        case .session(let id, let window): gLibrary.store(for: window)?.session(withID: id)?.askPending
        }
    }
    LinuxForegroundAutosave.start()
    let spawnPlan = gLibrary.launchSpawnPlan()
    LinuxLaunchTrace.mark("window library loaded")
    gSpawnRegistry.pacer.arm(order: spawnPlan.order, burst: spawnPlan.burst)
    ensureStarterFiles()
    installAppCSS()
    installLinuxTintCSS()
    installAppIcons()
    gControlServer.start()
    gHooks = LinuxHooks(library: gLibrary, configDirectory: ConfigPaths.configDirectory(
        setting: currentSettings.configDirectory,
        stateDir: ProcessInfo.processInfo.environment["AGTERM_STATE_DIR"],
        home: FileManager.default.homeDirectoryForCurrentUser))
    gLibrary.emitAppLaunched(ready: gControlServer.boundSocketPath != nil)
    // Quit cleanly on SIGTERM/SIGINT (session logout, `kill`, Ctrl+C) so flushOnQuit captures the
    // foreground commands + snapshot — without this a signal kills the process and loses the capture
    // (the macOS path runs through applicationWillTerminate). g_application_quit emits "shutdown".
    _ = g_unix_signal_add(SIGTERM, onQuitSignal, nil)
    _ = g_unix_signal_add(SIGINT, onQuitSignal, nil)
    // Re-push the system light/dark scheme to live surfaces whenever it changes.
    connect(adw_style_manager_get_default(), "notify::dark",
            unsafeBitCast(onColorSchemeChanged, to: GCallback.self), nil)
    // Re-measure the sidebar whenever a desktop setting its width floor derives from changes: GTK
    // resolves the sidebar CSS's `pt` size through `gtk-xft-dpi` (so GNOME "Large Text" widens every row
    // like a bigger sidebar font), the row minimum depends on the font FAMILY `gtk-font-name` resolves,
    // and `gtk-overlay-scrolling` decides whether the sidebar scroller's vertical bar floats over the
    // content or takes real width out of it (see `sidebarScrollbarOverhead`). Nil-guarded because
    // `g_signal_connect_data(NULL, …)` is a GLib CRITICAL, and GtkSettings has no default until a
    // display is open.
    if let desktopSettings = gtk_settings_get_default() {
        for signal in ["notify::gtk-xft-dpi", "notify::gtk-font-name", "notify::gtk-overlay-scrolling"] {
            connect(desktopSettings, signal,
                    unsafeBitCast(onDesktopSidebarMetricsChanged, to: GCallback.self), nil)
        }
        // Separate from that array: these re-derive the blink timer, not the sidebar width floor.
        for signal in ["notify::gtk-enable-animations", "notify::gtk-interface-reduced-motion"] {
            connect(desktopSettings, signal,
                    unsafeBitCast(onReducedMotionChanged, to: GCallback.self), nil)
        }
    }
    let ids = gLibrary.openIDs()
    let toOpen = ids.isEmpty ? [gLibrary.windows.first?.id].compactMap { $0 } : ids
    for id in toOpen { openWindow(id) }
    LinuxLaunchTrace.mark("restored windows presented")
    if !restoreModeKnown {
        gWindows.values.first?.showToast("Cannot read restore mode. Open Preferences to recover settings.json.")
    }
    if let controller = gWindows.values.first {
        _ = controller.reloadConfigForAppearanceChange(appearanceSide)
    }
    if restoreModeKnown, welcomeDue,
       ProcessInfo.processInfo.environment["AGTERM_ATSPI_SCENARIO"] == nil,
       ProcessInfo.processInfo.environment["AGTERM_ATSPI_OPEN_PREFERENCES"] == nil,
       let id = toOpen.first, let controller = gWindows[id] {
        var settings = currentSettings
        settings.welcomeShown = true
        try? settingsStore.save(settings)
        controller.showFirstRunWelcome()
    }
    #if DEBUG
    if let rawURL = ProcessInfo.processInfo.environment["AGTERM_ATSPI_OPEN_URL"], !rawURL.isEmpty {
        GhosttyApp.exerciseURLAction(rawURL)
    }
    // AT-SPI cannot focus an arbitrary Wayland client on compositors such as Hyprland. Present the
    // isolated smoke-test dialog during activation, while the initial surface is still being mapped,
    // so libadwaita exposes its pages without requiring compositor-specific pointer automation.
    if let pageName = ProcessInfo.processInfo.environment["AGTERM_ATSPI_OPEN_PREFERENCES"],
       let page = LinuxSettingsPage(rawValue: pageName),
       let id = gLibrary.frontmostWindowID ?? gLibrary.windows.first?.id {
        gWindows[id]?.showSettings(page: page)
    }
    #endif
}

func linuxStateDirectory() -> URL {
    if let path = ProcessInfo.processInfo.environment["AGTERM_STATE_DIR"], !path.isEmpty {
        return URL(fileURLWithPath: path, isDirectory: true)
    }
    return PersistenceStore.defaultDirectory
}

func linuxSettingsStore() -> LinuxSettingsStore {
    LinuxSettingsStore(directory: linuxStateDirectory())
}

/// On clean quit: capture each pane's foreground command (when restore is enabled), then flush every
/// open window's snapshot — AppStore only saves on structural mutations, so a live `cd` since the last
/// one would otherwise be lost.
private let onShutdown: @MainActor @convention(c) (OpaquePointer?, gpointer?) -> Void = { _, _ in
    MainActor.assumeIsolated {
        colorSchemeChangeDebouncer.cancel()
        gLibrary?.isTerminating = true
        flushOnQuit()
        for controller in gWindows.values { controller.stopRemotePresentations() }
        LinuxRemoteCatalogs.shutdown()
        gControlServer.nativeCatalogHeartbeat?()
        gControlServer.nativeCatalogHeartbeat = nil
        for stream in gControlServer.catalogStreams { stream.shutdown() }
        gControlServer.catalogStreams.removeAll()
        gControlServer.mailRelay.stop()
        gControlServer.shutdownPresentationStreams()
        gControlServer.shutdownOverlayJobs()
        gControlServer.shutdownPageStreams()
        gControlServer.stop()
        LinuxSurfaceRetirement.shared.drainForQuit()
    }
}

/// The app-wide stylesheet `installAppCSS` loads — internal (not private) so the tests can pin that
/// interpolated policy constants (the sidebar hover rule) actually reach the installed string.
let appCSS = """
    window.agterm-translucent { background-color: transparent; }   /* terminal translucency: ghostty's alpha reaches the compositor */
    \(LinuxQuickCardPolicy.cardCSS)
    \(SessionSwitcherPlacement.cardCSS)
    .agterm-switcher-dim { background-color: alpha(#000000, 0.2); }
    .agterm-switcher-row { padding: 6px 12px; border-radius: 6px; }
    .agterm-ask-shaded { background-color: rgba(0, 0, 0, 0.2); }
    .agterm-ask-panel { background-color: @dialog_bg_color; color: @dialog_fg_color; }
    .agterm-switcher-row.agterm-switcher-current { background-color: alpha(@popover_fg_color, 0.14); }  /* default theme; windowThemeCSS overrides */
    .agterm-hud-frameless { border: none; border-radius: 0; box-shadow: none; }
    .agterm-gl-error, .agterm-surface-error { color: #ffffff; background-color: alpha(#1e2228, 0.96); padding: 24px; border-radius: 10px; border: 1px solid alpha(#e5a50a, 0.5); }
    .agterm-dashboard { background-color: @window_bg_color; }
    .agterm-modal-header { border-bottom: 1px solid alpha(@window_fg_color, 0.12); }
    .agterm-dashboard-cell { border: 2px solid alpha(@window_fg_color, 0.16); border-radius: 10px; background-color: @view_bg_color; }
    .agterm-dashboard-cell.selected { border-color: @accent_color; box-shadow: 0 0 0 2px alpha(@accent_color, 0.35); }
    .agterm-dashboard-caption { background-color: alpha(@window_bg_color, 0.9); color: @window_fg_color; padding: 4px 8px; border-radius: 8px; }
    .agterm-palette-badge { font-size: 0.8em; padding: 1px 6px; border-radius: 6px; background-color: alpha(@window_fg_color, 0.14); color: alpha(@window_fg_color, 0.7); }  /* keymap-command pill */
    .agterm-sidebar #workspace-row .workspace-add-session { opacity: 0; }
    .agterm-sidebar #workspace-row:hover .workspace-add-session { opacity: 1; }
    \(LinuxSidebarPolicy.sidebarHoverCSS)   /* passive rows lose `.activatable`, so hover keys on bare `:hover` — contract + pins live on the constant; see agterm-linux/docs/sidebar.md */
    /* trailing content inset inside the rounded selection row; a row margin would indent the highlight itself */
    .agterm-session-row-content { padding-right: 6px; }
    .agterm-companion-disclosure { min-width: 0; min-height: 0; padding: 0; }
    \(LinuxSidebarPolicy.sidebarRenameCSS)
    \(LinuxPaneCard.css)
    """

/// Install the app-wide CSS once, at the application priority so it layers over the theme without
/// overriding user CSS.
@MainActor private func installAppCSS() {
    guard let display = gdk_display_get_default() else { return }
    let provider = OpaquePointer(gtk_css_provider_new())
    appCSS.withCString { gtk_css_provider_load_from_string(cast(provider), $0) }
    // GTK_STYLE_PROVIDER_PRIORITY_APPLICATION = 600; the macro cast isn't available in Swift, the
    // GtkCssProvider pointer is passed straight through as the GtkStyleProvider.
    gtk_style_context_add_provider_for_display(display, provider, 600)
}

/// Custom symbolic icon search paths, highest priority first. The dist tarball ships them under
/// `<bundle>/share/icons`; dev runs can point `AGTERM_ICON_RESOURCES` at `agterm-linux/Resources/icons`,
/// or fall back to the common repo-root / package-root working directories.
nonisolated private func iconResourceCandidates() -> [String] {
    let env = ProcessInfo.processInfo.environment
    var candidates: [String] = []
    if let override = env["AGTERM_ICON_RESOURCES"], !override.isEmpty { candidates.append(override) }
    if let arg0 = CommandLine.arguments.first, !arg0.isEmpty {
        let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
        let raw = URL(fileURLWithPath: arg0)
        let executable = raw.path.hasPrefix("/") ? raw : cwd.appendingPathComponent(arg0)
        let bundleRoot = executable.resolvingSymlinksInPath().deletingLastPathComponent().deletingLastPathComponent()
        candidates.append(bundleRoot.appendingPathComponent("share/icons", isDirectory: true).path)
    }
    let cwd = FileManager.default.currentDirectoryPath
    candidates.append((cwd as NSString).appendingPathComponent("Resources/icons"))
    candidates.append((cwd as NSString).appendingPathComponent("agterm-linux/Resources/icons"))
    return candidates
}

/// Register the custom symbolic icons (the macOS-matching toolbar glyphs: split / scratch / quick /
/// new-workspace / new-session / flag) by adding their directory to the icon theme. Installed builds
/// can also resolve them from the user's hicolor theme (see scripts/install-linux.sh).
@MainActor private func installAppIcons() {
    guard let display = gdk_display_get_default() else { return }
    let theme = gtk_icon_theme_get_for_display(display)
    for iconsDir in iconResourceCandidates() where FileManager.default.fileExists(atPath: iconsDir) {
        iconsDir.withCString { gtk_icon_theme_add_search_path(theme, $0) }
    }
}

@MainActor private let colorSchemeChangeDebouncer = Debouncer()
private let colorSchemeChangeDebounceInterval: TimeInterval = 0.05

@MainActor private func colorSchemeReloadContext() -> AppearanceReloadContext {
    let settings = linuxSettingsStore().load()
    return AppearanceReloadContext(
        followsSystemAppearance: settings.followSystemAppearance == true,
        hasLightSlot: settings.theme != nil,
        hasDarkSlot: settings.darkTheme != nil,
        currentSide: LinuxAppearanceSide(isDark: AppController.systemIsDark)
    )
}

private let onColorSchemeChanged: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { _, _, _ in
    MainActor.assumeIsolated {
        colorSchemeChangeDebouncer.schedule(after: colorSchemeChangeDebounceInterval) {
            let context = colorSchemeReloadContext()
            let plan = gAppearanceReloadPolicy.plan(for: context)
            synchronizeLiveColorScheme(plan.side)
            guard plan.requiresConfigReload else { return }
            guard let controller = gWindows.values.first,
                  controller.reloadConfigForAppearanceChange(plan.side) else { return }
            for ctl in gWindows.values { ctl.rebuildSettingsForColorSchemeChange() }
        }
    }
}

/// A desktop text-scale or UI-font change — FORCE a rebuild of every sidebar so every label is
/// re-measured under the new CSS. Deferred through `scheduleSidebarMetadataRefresh`, never a direct
/// sync: it coalesces the notify burst and gates on `sidebarInteractionInProgress`, so a rebuild
/// cannot land on a live inline rename.
///
/// IMPORTANT: never route it through the shared `AppController.softCloseReconcile` — its `arm()`
/// supersedes the pending job, stranding held sessions' surfaces. See `agterm-linux/docs/sidebar.md`.
private let onDesktopSidebarMetricsChanged: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { _, _, _ in
    MainActor.assumeIsolated {
        // Synchronously, BEFORE the deferred rebuild: the cached scrollbar reservation is exactly what
        // `gtk-overlay-scrolling` moves, and the rebuild below is what re-measures through it.
        AppController.invalidateSidebarScrollbarOverhead()
        for ctl in gWindows.values { ctl.scheduleSidebarMetadataRefresh(forced: true) }
    }
}

/// A desktop reduce-motion preference flipped (either signal feeding `linuxPrefersReducedMotion`). The
/// `agterm-blink` marker survives while the pulse is suppressed — only the timer stops — so restoring
/// motion resumes it with no status call.
private let onReducedMotionChanged: @MainActor @convention(c)
    (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { _, _, _ in
        MainActor.assumeIsolated {
            for ctl in gWindows.values { ctl.resyncBlinkPhase() }
        }
    }

/// SIGTERM/SIGINT → quit the GApplication on the main loop so its "shutdown" handler (flushOnQuit) runs.
/// Returns G_SOURCE_REMOVE (the signal source is one-shot — the app is on its way out).
private let onQuitSignal: @MainActor @convention(c) (gpointer?) -> gboolean = { _ in
    MainActor.assumeIsolated { if let app = gApp { g_application_quit(GAPP(app)) } }
    return 0
}

/// The `app.reveal` action handler: a clicked notification fires this with the pane-qualified identity
/// (`window:session:pane`) or, for older/plain notifications, just the session id.
private let onRevealAction: @MainActor @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void = { _, param, _ in
    guard let param, let cstr = g_variant_get_string(param, nil) else { return }
    let target = String(cString: cstr)
    MainActor.assumeIsolated {
        if let parsed = TerminalNotification.parseIdentity(target) {
            revealSession(parsed.sessionID, windowID: parsed.windowID, pane: parsed.pane)
        } else if let id = UUID(uuidString: target) {
            revealSession(id)
        }
    }
}

/// Reveal a notification target, reopening its encoded window when needed. Legacy session-only targets
/// still search open windows. Unknown windows, sessions, and vanished split/overlay panes are safe no-ops
/// or fall back to the primary pane.
@MainActor func revealSession(_ id: UUID, windowID: UUID? = nil, pane: PaneRole = .main) {
    let controller: AppController?
    if let windowID {
        guard gLibrary.windows.contains(where: { $0.id == windowID }) else { return }
        openWindow(windowID)
        controller = gWindows[windowID]
    } else {
        controller = gWindows.values.first { $0.store.session(withID: id) != nil }
    }
    guard let controller else { return }
    let session = controller.store.session(withID: id)
    guard let focus = LinuxNotificationRevealFocus.resolve(
        pane: pane, sessionExists: session != nil,
        hasSplit: session?.hasSplit ?? false,
        coverActive: (session?.programOverlayVisible ?? false) || (session?.scratchActive ?? false)
    ), let session else { return }
    let wantSplit = focus == .split
    session.splitFocused = wantSplit
    gtk_window_present(WIN(controller.windowPointer))
    controller.selectSession(id)
    if focus == .overlay,
       let cover = session.programOverlayVisible ? controller.overlaySurfaces[id] : controller.scratchSurfaces[id] {
        cover.grabFocus(supersedingPopoverCapture: true)
    } else if session.hasSplit {
        controller.focusPane(wantSplit: wantSplit)
    } else {
        controller.sessionFocusTarget(for: id, wantSplit: false)?
            .grabFocus(supersedingPopoverCapture: true)
    }
}

/// Reconcile the Linux auto-follow selection into GTK without raising or focusing a background
/// window. A covering scratch terminal is hidden when the blocked status belongs to a regular pane.
@MainActor func handleAutoFollow(_ id: UUID?, statusPane: StatusPane?) {
    guard let id, let windowID = gLibrary.windowID(forSession: id),
          let controller = gWindows[windowID],
          let session = controller.store.session(withID: id) else { return }
    // The selection made by AppStore stands, but terminal zoom owns the visible surface. Do not mutate
    // scratch visibility or split focus behind that layer; the selected session appears when zoom exits.
    guard controller.terminalZoom.target == nil else {
        controller.syncSidebarSelection()
        controller.updateTitle()
        controller.syncSidebar()
        return
    }
    // Prefer the coordinator's pre-selection snapshot. An auto-reset indicator is cleared by
    // AppStore.selectSession before this host-side reconciliation runs.
    switch statusPane ?? session.agentIndicator.statusPane ?? .left {
    case .left:
        if session.scratchActive { controller.store.toggleScratch(id) }
        if session.hasSplit { controller.store.setPaneFocus(false, forSession: id) }
    case .right:
        if session.scratchActive { controller.store.toggleScratch(id) }
        if session.hasSplit { controller.store.setPaneFocus(true, forSession: id) }
    case .scratch:
        if !session.scratchActive { controller.store.toggleScratch(id) }
    }
    // Quick is a visible terminal overlay with its own first responder. Reconcile the selection beneath
    // it, but do not steal keyboard focus from the terminal the user can actually see.
    let shouldFocus = !controller.quickVisible
        && gtk_window_is_active(WIN(controller.windowPointer)) != 0
    controller.reconcile(focusActive: shouldFocus)
}
