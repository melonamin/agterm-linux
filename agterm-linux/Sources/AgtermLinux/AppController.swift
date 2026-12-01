// Drives the GTK UI from agtermCore's AppStore: an AdwNavigationSplitView with a
// workspace/session sidebar and a stable GtkOverlay deck reconciled from the shared model.
// The Swift importer maps GObject types inconsistently. Typed GTK pointers use the W/WIN/GLBR/cast
// helpers; opaque GTK objects take the stored OpaquePointer directly.
import CGtk
import LinuxIntegrations
import agtermCore
import Foundation
/// Frontmost-controller resolver for deliberately app-global actions only: unaddressed control commands,
/// fallback clipboard prompts, and the status-sound error-bell fallback.
/// Per-window callbacks use ControllerWidgetContext or a source-owned weak context.
@MainActor var gController: AppController?
@MainActor
final class AppController {
    let store: AppStore             // this window's tree (owned by the shared WindowLibrary)
    let autoFollowCoordinator: LinuxAutoFollowCoordinator
    let windowID: UUID
    let library: WindowLibrary
    let customCommandOrigin: LinuxCustomCommandOrigin
    let remoteTransport = LinuxPresentationTransport()
    var replicaPages: [UUID: LinuxReplicaPageRecord] = [:]
    var replicaPageFlushCancel: (@MainActor () -> Void)?
    var remoteClients: [UUID: RemotePresentationClient] = [:]
    let remoteOpeners = LinuxRemoteOpeners()
    var remoteTickCancel: (@MainActor () -> Void)?
    let window: OpaquePointer        // AdwApplicationWindow
    let deck: OpaquePointer          // GtkOverlay (one stable overlay child per session)
    var contentBox: OpaquePointer?   // vertical box [search + deck-overlay]
    var deckOverlay: OpaquePointer?  // window GtkOverlay over the whole split (sidebar + deck)
    var switcherScroller: OpaquePointer?  // the Ctrl-Tab card; its parent dim is the overlay child
    var switcherRows: [UUID: OpaquePointer] = [:]  // that card's rows, built once per cycle
    var switcherRevealTick: guint = 0  // pending frame-clock retry revealing the highlighted row
    var toastOverlay: OpaquePointer? // AdwToastOverlay wrapping the content, for transient banners
    var bottomBar: OpaquePointer?    // the sidebar footer toolbar (compact/tall padding setting)
    var sidebarHeader: OpaquePointer? // sidebar AdwHeaderBar (hidden-toolbar mode)
    var contentHeader: OpaquePointer? // content AdwHeaderBar (hidden-toolbar mode)
    var glErrorLabel: OpaquePointer? // the persistent "no GL context" overlay (added once)
    var quickSurface: GhosttySurface?  // the window-level quick terminal (floating panel)
    var quickFrame: OpaquePointer?   // the card frame holding the quick surface
    var quickVisible = false
    /// Pending compositor state, used to serialize rapid GTK fullscreen toggles.
    var fullscreenDesired: Bool?
    var fullscreenTransitionInFlight = false
    var fullscreenTransitionTimeout: UInt32 = 0
    let terminalZoom = TerminalZoomController(); let dashboard = DashboardController(); let dashboardRuntime = DashboardRuntime()
    var zoomPendingRatioRestore: Set<UUID> = []
    var zoomHeader: OpaquePointer?; var zoomTitleLabel: OpaquePointer?
    var splitToggleBtn: OpaquePointer?    // title-bar split toggle (swaps to .fill when active)
    var scratchToggleBtn: OpaquePointer?  // title-bar scratch toggle (swaps to .fill when active)
    var recentSessionsButton: OpaquePointer? // title-bar MRU session picker
    var attentionButton: OpaquePointer?   // optional title-bar attention indicator button
    var dashboardButton: OpaquePointer?   // title-bar MRU dashboard toggle
    var quickToggleBtn: OpaquePointer?; var sidebarToggleBtn: OpaquePointer?; var titleWidget: OpaquePointer?; var titlebarDividerAfterA: OpaquePointer?; var titlebarDividerAfterB: OpaquePointer?
    var interfaceWidgets: [InterfaceElement: OpaquePointer] = [:]
    var footerNewWorkspaceButton: OpaquePointer?; var footerNewSessionButton: OpaquePointer?
    var footerFocusFilterButton: OpaquePointer?; var footerFlaggedButton: OpaquePointer?
    var sessionPickerPopover: OpaquePointer?; var sessionPickerContexts: [SessionPickerRowContext] = []
    var sessionPickerSuppressesAutoFollow = false
    var sessionPickerShowsAttention = false
    let sidebarBox: OpaquePointer    // GtkBox holding per-workspace sections
    var splitView: OpaquePointer!    // root GtkPaned (collapsible, resizable sidebar)
    // Command palette (Ctrl+Shift+P)
    var paletteWindow: OpaquePointer?
    var paletteList: OpaquePointer?
    var paletteAll = LinuxPaletteList()
    var paletteItems: [LinuxPaletteItem] = []
    // Native control picker (`agtermctl pick`), one pending request per window.
    let pickController = PickController()
    var controlPickWindow: OpaquePointer?
    var controlPickList: OpaquePointer?
    var controlPickEntry: OpaquePointer?
    var controlPickRows: [LinuxControlPickRow] = []
    var controlPickSuppressesAutoFollow = false
    var controlPickCompletion: ((ControlPickResult) -> Void)?
    var guiAskSuppressesAutoFollow = false
    var guiAskWindow: OpaquePointer?
    var replicaGUIAskSessionID: UUID?
    var guiAskButtons: [OpaquePointer] = []
    var guiAskNavigation: AskNavigation?
    var guiAskForm: LinuxAskFormWidgets?
    var terminalAskSurfaces: [UUID: LinuxAskSurface] = [:]
    // In-terminal search bar (Ctrl+Shift+F)
    var searchBar: OpaquePointer?
    var searchEntry: OpaquePointer?
    var searchSuppressesAutoFollow = false
    var searchMatchLabel: OpaquePointer?
    var searchSessionID: UUID?
    var searchSurface: GhosttySurface?
    var searchTotal: Int?
    var searchSelected: Int?
    // Theme picker (live preview). The unpersisted preview override itself — `themePreviewSettings` and its
    // `previewTheme`/`applyTheme` setters — lives in `GhosttyConfigTheme.swift`, next to the resolvers that
    // read it.
    var themeWindow: OpaquePointer?
    var themeList: OpaquePointer?
    var themeItems: [String] = []
    var themeCommitted: String?
    /// Coalesces rapid theme-picker arrow/typing previews so a burst collapses to one config rebuild
    /// (mirrors the macOS SettingsModel preview debounce). Commit/cancel/close cancel it and act now.
    let themePreviewDebouncer = Debouncer()
    static let themePreviewDebounceInterval: TimeInterval = 0.07
    // Independent debouncers coalesce layout saves and terminal-metadata sidebar refreshes.
    let layoutSaveDebouncer = Debouncer()
    let sidebarMetadataDebouncer = Debouncer()
    /// Owner-scoped, cancellable retries for persisted split divider restoration.
    let splitRatioRestore = SplitRatioRestoreCoordinator()
    /// GtkPaned may emit `notify::position` while its orientation changes. Ignore that transient
    /// geometry so transposing a split cannot persist a ratio measured against the wrong axis.
    var splitAxisTransitions: Set<UUID> = []
    /// The trailing deck reconcile a soft close arms: cancellable at window close and deferred while a
    /// sidebar interaction is live (see `SoftCloseReconcileCoordinator`).
    let softCloseReconcile = SoftCloseReconcileCoordinator(
        retryInterval: AppController.sidebarInteractionRetryInterval)
    var surfaces: [UUID: GhosttySurface] = [:]        // primary pane per session
    var splitSurfaces: [UUID: GhosttySurface] = [:]   // second pane (when split)
    var scratchSurfaces: [UUID: GhosttySurface] = [:] // full-overlay scratch shell
    var overlaySurfaces: [UUID: GhosttySurface] = [:]  // ephemeral overlay terminal (runs a command)
    var leftOverlaySurfaces: [UUID: GhosttySurface] = [:]; var rightOverlaySurfaces: [UUID: GhosttySurface] = [:]
    var leftOverlayWashes: [UUID: OpaquePointer] = [:]; var rightOverlayWashes: [UUID: OpaquePointer] = [:]
    var leftOverlayWashProviders: [UUID: OpaquePointer] = [:]; var rightOverlayWashProviders: [UUID: OpaquePointer] = [:]
    var floatingOverlayFrames: [UUID: OpaquePointer] = [:]  // overlay rendered as a floating sized panel
    var htmlSessionFrames: [UUID: OpaquePointer] = [:] // subset owned by WebKit pages, not Ghostty surfaces
    var sessionPanes: [UUID: OpaquePointer] = [:]     // GtkPaned (main content) per session
    var primaryPaneHosts: [UUID: OpaquePointer] = [:] // GtkOverlay holding primary + its pane cover
    var splitPaneHosts: [UUID: OpaquePointer] = [:]   // GtkOverlay holding split + its pane cover
    var sessionStacks: [UUID: OpaquePointer] = [:]    // outer GtkStack (main <-> scratch), the deck page
    var rowSession: [OpaquePointer: UUID] = [:]; var sidebarSelectionAnchor: UUID?
    // Press/release timing for session-row clicks: remembers a deferred collapse so the release
    // never re-derives the decision from live modifier state (LinuxSidebarPolicy.SessionClickTracker).
    var sessionClickTracker = LinuxSidebarPolicy.SessionClickTracker()
    // The post-rebuild accessible-selection re-publish (GTK resets the published SELECTED
    // state while rooting rebuilt rows); disarmed in `windowWillClose`.
    let selectionRepublish = SelectionRepublishCoordinator()
    var nameLabels: [OpaquePointer: (id: UUID, isWorkspace: Bool)] = [:]  // name label -> rename target (double-click)
    let sidebarRuntime = SidebarRuntime()          // rendered snapshot + the widgets it is keyed to
    var workspaceDiscButtons: [OpaquePointer: UUID] = [:]  // disclosure button -> workspace (collapse toggle)
    // The session/workspace currently being inline-renamed (nil = none). One value instead of an
    // id + is-workspace pair, so the "is-workspace" flag can't drift from the id.
    enum RenameTarget {
        case session(UUID)
        case workspace(UUID)
        var id: UUID {
            switch self {
            case .session(let id), .workspace(let id): return id
            }
        }
        var isWorkspace: Bool { if case .workspace = self { return true }; return false }
    }
    var renaming: RenameTarget?
    var renameEntry: OpaquePointer?  // the live rename GtkEntry (focused after rebuild)
    var sidebarScroller: OpaquePointer?               // the sidebar's GtkScrolledWindow (scroll-to-selected)
    var contextMenuSession: UUID?                     // the session a row context menu targets
    var contextMenuWorkspace: UUID?                   // the workspace a header context menu targets
    var pendingDeleteWorkspace: UUID?                 // workspace awaiting the delete-confirm response
    var pendingCloseSession: UUID?                    // session awaiting the close-confirm response
    var pendingDeleteWindow: UUID?                    // window awaiting the delete-confirm response
    var pendingRenameWindow: UUID?                    // window awaiting the rename-dialog response
    var pendingRenameEntry: OpaquePointer?            // the rename dialog's GtkEntry
    var settingsDialog: OpaquePointer?
    // The Keyboard Shortcuts / About dialogs currently up. Each retains this controller through its
    // "closed" handler, so `windowWillClose` must force-close them alongside the other dialogs.
    var auxiliaryDialogs: [OpaquePointer] = []
    var settingsCustomDirectoryRow: OpaquePointer?
    var settingsConfigDirectoryRow: OpaquePointer?
    var settingsAutoFollowAwayRow: OpaquePointer?
    var settingsInterfaceRows: [OpaquePointer: InterfaceElement] = [:]
    var integrationRows: [IntegrationKind: OpaquePointer] = [:]
    var integrationKindButtons: [IntegrationKind: OpaquePointer] = [:]
    var integrationButtons: [OpaquePointer: IntegrationPlanKind] = [:]
    var integrationRefreshGeneration: UInt64 = 0
    var pendingIntegrationPlan: IntegrationPlan?
    var integrationOperationInFlight = false
    var pendingBackgroundOpacity: Double?
    var backgroundOpacityPending = false
    var backgroundSettingsSource: guint = 0
    var confirmedClose = false                       // set once the quit-confirm is accepted
    var quitDontAskCheck: OpaquePointer?             // the open quit-confirm's "Don't ask again" box
    var sessionSwitcher = SessionSwitcherModel()                                  // Ctrl-Tab hold-to-cycle state
    var heldControlKeys = HeldControlKeys()                      // which Ctrl keys are down (the commit signal)
    var contextMenuPopover: OpaquePointer?                       // live row context menu
    var closingContextMenuPopover: OpaquePointer?                // closed by GTK, detach pending (contextMenuDidClose)
    var popoverTookKeyboardFromSearchEntry = false               // set at popup: it took the keyboard from a live search
    var pendingWorkspaceToggle: UUID?
    var cancelPendingWorkspaceToggleTimer: (@MainActor () -> Void)?
    var sessionProgress: [UUID: Int] = [:]            // per-session OSC 9;4 progress
    var lastHudGeometryDeckSize: (Int32, Int32)?
    // Keymap dispatch state (see KeymapDispatch.swift): the parsed keymap.conf, the resolved built-in
    // chord -> action map (user override else Linux default), and the custom-command leader matcher.
    // Loaded at launch + rebuilt on reload. Internal (not private) so the KeymapDispatch extension reaches them.
    var keymap = Keymap(builtinOverrides: [:], commands: [])
    var keymapDiagnostics: [KeymapDiagnostic] = []
    var resolvedBuiltinChords: [Chord: BuiltinAction] = [:]
    var customCommandEngine: CustomCommandEngine {
        get { LinuxLeaderState.shared.engine }
        set { LinuxLeaderState.shared.engine = newValue }
    }
    var leaderTimeout: guint {
        get { LinuxLeaderState.shared.timeout }
        set { LinuxLeaderState.shared.timeout = newValue }
    }
    static var homeCwd: String { ConfigPaths.defaultNewSessionCwd() }
    /// The main window, exposed to the palette extension (different file).
    var windowPointer: OpaquePointer { window }
    /// The primary surface for a session, exposed to the search extension (different file).
    func surface(for id: UUID?) -> GhosttySurface? { id.flatMap { surfaces[$0] } }
    init(app: OpaquePointer?, windowID: UUID, library: WindowLibrary,
         commandProcessLauncher: any LinuxProcessLaunching = FoundationLinuxProcessLauncher()) {
        // This window's tree comes from the shared WindowLibrary (which loaded/seeded/
        // migrated it from windows/<id>.json). AppStore.save() targets that per-window file.
        self.windowID = windowID
        self.library = library
        customCommandOrigin = LinuxCustomCommandOrigin(launcher: commandProcessLauncher)
        let store = library.store(for: windowID) ?? AppStore()
        self.store = store
        autoFollowCoordinator = LinuxAutoFollowCoordinator(store: store)
        window = OpaquePointer(adw_application_window_new(APPW(app)))
        attachControllerContext(to: window, windowID: windowID)
        installEmptyWindowKeyController(on: window)
        installSessionSwitchCapture(on: window)
        // restore the window's last on-screen size (Wayland: size only — the compositor owns position),
        // else the default. set BEFORE present so the window maps at the saved size.
        if let geo = library.geometry(forWindow: windowID), geo.width > 0, geo.height > 0 {
            gtk_window_set_default_size(WIN(window), Int32(geo.width), Int32(geo.height))
        } else {
            gtk_window_set_default_size(WIN(window), 1100, 700)
        }
        deck = makeTerminalDeck()
        gtk_widget_add_css_class(W(deck), "agterm-deck")
        gtk_widget_set_hexpand(W(deck), 1); gtk_widget_set_vexpand(W(deck), 1)
        sidebarBox = OpaquePointer(gtk_box_new(GTK_ORIENTATION_VERTICAL, 2))
        gtk_widget_set_vexpand(W(sidebarBox), 1); installHudGeometryTracking(); installSidebarDirectoryDropTarget()
        // Sidebar header: regular GTK desktops keep left-side controls; Hyprland owns window actions.
        let sidebarHeader = OpaquePointer(adw_header_bar_new())
        self.sidebarHeader = sidebarHeader
        let decorationLayout = LinuxDesktopEnvironment.hidesClientSideWindowButtons() ? ":" : "close,minimize,maximize:"
        decorationLayout.withCString { adw_header_bar_set_decoration_layout(sidebarHeader, $0) }
        let scroller = OpaquePointer(gtk_scrolled_window_new())
        sidebarScroller = scroller
        gtk_widget_add_css_class(W(scroller), "agterm-sidebar")   // theme-bg tint target
        gtk_scrolled_window_set_child(scroller, W(sidebarBox))
        let sidebarToolbar = OpaquePointer(adw_toolbar_view_new())
        adw_toolbar_view_add_top_bar(sidebarToolbar, W(sidebarHeader))
        adw_toolbar_view_set_content(sidebarToolbar, W(scroller))
        // Bottom bar (mirrors the macOS sidebar footer): New Window on the left, Flagged-view toggle on
        // the right, flat buttons with a spacer between.
        let bottomBar = OpaquePointer(gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6))
        self.bottomBar = bottomBar
        for m in [gtk_widget_set_margin_start, gtk_widget_set_margin_end] { m(W(bottomBar), 6) }
        applyToolbarMode()
        func footerButton(_ icon: String, _ tip: String, _ cb: @escaping @convention(c) (OpaquePointer?, gpointer?) -> Void) -> OpaquePointer? {
            let b = OpaquePointer(gtk_button_new_from_icon_name(icon))
            gtk_widget_set_tooltip_text(W(b), tip)
            gtk_button_set_has_frame(BUTTON(b), 0)
            gtk_widget_set_focus_on_click(W(b), 0)
            connect(b, "clicked", unsafeBitCast(cb, to: GCallback.self))
            return b
        }
        footerNewWorkspaceButton = footerButton("agterm-new-workspace-symbolic", "New Workspace", onNewWorkspace)
        footerNewSessionButton = footerButton("agterm-new-session-symbolic", "New Session", onNewSession)
        gtk_box_append(cast(bottomBar), W(footerNewWorkspaceButton)); gtk_box_append(cast(bottomBar), W(footerNewSessionButton))
        let spacer = OpaquePointer(gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0))
        gtk_widget_set_hexpand(W(spacer), 1)
        gtk_box_append(cast(bottomBar), W(spacer))
        footerFocusFilterButton = footerButton(
            "agterm-grid-symbolic", "Show Only Focused Workspaces", onWorkspaceFilterToggle)
        gtk_box_append(cast(bottomBar), W(footerFocusFilterButton))
        footerFlaggedButton = footerButton("agterm-flag-symbolic", "Show Flagged Only", onFlaggedToggle)
        gtk_box_append(cast(bottomBar), W(footerFlaggedButton))
        adw_toolbar_view_add_bottom_bar(sidebarToolbar, W(bottomBar))

        // Content side: header over [search bar (hidden) + deck]. No menu button and no window controls
        // on the right (matching macOS — the window controls live on the left, on the sidebar header);
        // the right side carries only the terminal toggles. The palette is still on Ctrl+Shift+P.
        let contentHeader = OpaquePointer(adw_header_bar_new())
        self.contentHeader = contentHeader
        adw_header_bar_set_show_start_title_buttons(contentHeader, 0)
        adw_header_bar_set_show_end_title_buttons(contentHeader, 0)
        installInterfaceTitle(in: contentHeader)
        // Title-bar session pickers and terminal toggles mirror the macOS top-right action cluster.
        // `pack_end` stacks leftward, so construction proceeds from the visual right edge.
        // Sidebar toggle on the LEFT (macOS sidebar.left), always visible so a hidden sidebar can return.
        sidebarToggleBtn = linuxHeaderToggle(contentHeader, "agterm-sidebar-symbolic",
                                             LinuxChromeTooltip.text("Toggle Sidebar", .toggleSidebar),
                                             onSidebarToggle, packStart: true)
        installPreferencesShortcut()
        // Left-to-right: Recent, Attention | Scratch, Split | Dashboard, Quick; split/scratch gain fill when active.
        quickToggleBtn = linuxHeaderToggle(contentHeader, "agterm-quick-symbolic", LinuxChromeTooltip.text("Quick Terminal", .quickTerminal), onQuickToggle)
        dashboardButton = linuxHeaderToggle(contentHeader, "agterm-grid-symbolic", LinuxChromeTooltip.text("Dashboard", .dashboard), onDashboardToggle)
        titlebarDividerAfterB = linuxHeaderSeparator(contentHeader)
        splitToggleBtn = linuxHeaderToggle(contentHeader, "agterm-split-symbolic", LinuxChromeTooltip.text("Toggle Split", .toggleSplit), onSplitToggle)
        scratchToggleBtn = linuxHeaderToggle(contentHeader, "agterm-scratch-symbolic", LinuxChromeTooltip.text("Scratch Terminal", .toggleScratch), onScratchToggle)
        titlebarDividerAfterA = linuxHeaderSeparator(contentHeader)
        attentionButton = linuxHeaderToggle(contentHeader, "agterm-attention-symbolic",
                                            LinuxChromeTooltip.text("Show sessions that need attention", .showAttention), onAttentionButton)
        recentSessionsButton = linuxHeaderToggle(contentHeader, "agterm-recent-symbolic",
                                                 LinuxChromeTooltip.text("Recent Sessions", shortcut: "Ctrl+Tab"), onRecentSessionsButton)
        registerInterfaceWidgets(sidebarToggle: sidebarToggleBtn)
        installOverlayToggle(in: contentHeader)
        LinuxHudLinkRouter.install(on: window, controller: self)
        updateAttentionButton()
        updateDashboardButton()
        applyInterfaceElements()
        let contentToolbar = OpaquePointer(adw_toolbar_view_new())
        adw_toolbar_view_add_top_bar(contentToolbar, W(contentHeader))
        installZoomHeader(in: contentToolbar)   // hidden until a terminal zoom swaps it for contentHeader
        let contentBox = OpaquePointer(gtk_box_new(GTK_ORIENTATION_VERTICAL, 0))
        self.contentBox = contentBox
        buildSearchBar()
        gtk_box_append(cast(contentBox), W(searchBar))
        gtk_box_append(cast(contentBox), W(deck))
        adw_toolbar_view_set_content(contentToolbar, W(contentBox))
        let split = buildSidebarSplit(sidebar: sidebarToolbar, content: contentToolbar)
        applyToolbarMode()
        applySidebarFontSize()
        applyInterfaceFontSize()
        // The whole split (sidebar + deck) sits under a GtkOverlay so the quick terminal can float over
        // the FULL window content (matching macOS), not just the deck.
        let windowOverlay = OpaquePointer(gtk_overlay_new())
        self.deckOverlay = windowOverlay
        gtk_overlay_set_child(windowOverlay, W(split))
        installQuickCardPlacement(on: windowOverlay)   // percent-sized quick card; see AppControllerCallbacks
        // An AdwToastOverlay wraps the content so the app can surface transient banners (keymap/config
        // parse diagnostics, command failures) without a modal — the GTK analogue of the macOS banner.
        let toast = OpaquePointer(adw_toast_overlay_new())
        self.toastOverlay = toast
        adw_toast_overlay_set_child(toast, W(windowOverlay))
        adw_application_window_set_content(cast(window), W(toast))
        terminalZoom.targetResolver = { [weak self] in
            guard let self else { return nil }
            return self.quickVisible ? .quick : TerminalZoomController.resolveTarget(store: self.store)
        }
        TerminalZoomRegistry.shared.register(windowID, controller: terminalZoom)
        DashboardControllerRegistry.shared.register(windowID, controller: dashboard)
        PickRegistry.shared.register(windowID, controller: pickController)
        observeControlPick()

        // Become frontmost on activation (routes global shortcuts + control to this window);
        // tear down + deregister when the window closes.
        let me = Unmanaged.passUnretained(self).toOpaque()
        connect(window, "notify::is-active", unsafeBitCast(onWindowActive as @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void, to: GCallback.self))
        connect(window, "notify::fullscreened", unsafeBitCast(onWindowFullscreened as @convention(c) (OpaquePointer?, OpaquePointer?, gpointer?) -> Void, to: GCallback.self))
        connect(window, "close-request", unsafeBitCast(onWindowCloseRequest as @convention(c) (OpaquePointer?, gpointer?) -> gboolean, to: GCallback.self), me)
        connect(window, "map", unsafeBitCast(onWindowMapped as @convention(c) (OpaquePointer?, gpointer?) -> Void, to: GCallback.self))
        connect(window, "unmap", unsafeBitCast(onWindowUnmapped as @convention(c) (OpaquePointer?, gpointer?) -> Void, to: GCallback.self))

        applyWindowTranslucency()
        applyAutoFollowSettings()
        gtk_window_present(WIN(window))
        applySidebarThemeColor()   // tint the sidebar to the terminal theme background
        loadKeymapAtStartup()   // this window's own keymap.conf caches; NOT an app-wide reload
        reconcile()
        becameFrontmost()
    }
    // MARK: - Actions
    func newSession() {
        guard let wsID = store.currentWorkspaceID else { return }
        noteUserActivity()
        createSessionFromGUI(in: wsID)
        reconcile()
    }
    func newSessionCwd() -> String {
        Self.newSessionCwd(settings: linuxSettingsStore().load(), activeSession: store.activeSession)
    }
    func newWorkspace() {
        noteUserActivity()
        createWorkspaceFromGUI()
        reconcile()
    }
    func selectSession(_ id: UUID, userInitiated: Bool = true) {
        let prev = store.selectedSessionID
        if prev != id { endSearchForSelectionChange() }
        if userInitiated { noteUserActivity() }
        store.selectSession(id)
        NotificationManager.withdraw(windowID: windowID, sessionID: id)
        showActive()
        syncSidebarSelection()
        updateTitle()
        updateRecentSessionsButton()
        syncSidebar()
    }

    func navigate(_ dir: SessionNavigation, userInitiated: Bool = true) {
        if userInitiated { noteUserActivity() }
        store.navigateSession(dir)
        showActive()
        syncSidebarSelection()
        updateTitle()
        syncSidebar()
    }
    /// Defer scrolling until the selected sidebar row is allocated; a declined attempt retries on the
    /// frame clock (`agterm-linux/docs/main-loop.md`).
    func scrollRowIntoView(_ row: OpaquePointer) {
        guard let scroller = sidebarScroller else { return }
        _ = g_object_ref(RAW(scroller)); _ = g_object_ref(RAW(row))
        let scrollerAddress = Int(bitPattern: scroller), rowAddress = Int(bitPattern: row)
        runOnMain { MainActor.assumeIsolated {
            guard let scroller = OpaquePointer(bitPattern: scrollerAddress),
                  let row = OpaquePointer(bitPattern: rowAddress) else { return }
            defer { g_object_unref(RAW(scroller)); g_object_unref(RAW(row)) }
            // The refs above hold only these two widgets, not `sidebarBox` or the live scroller slot.
            guard gWindows[self.windowID] === self else { return }
            guard let generation = self.sidebarRuntime.scrollRetry.request(row: row, attempt: {
                self.tryScrollRowIntoView(row, ticksElapsed: 0) == .wait
            }) else { return }
            self.scheduleSidebarScrollRetry(row: row, generation: generation)
        } }
    }

    /// One attempt, and what the caller should do about it. `.scroll` means the row was resolvable —
    /// whether or not the adjustment actually had to move. The parent is re-resolved every attempt and must
    /// be the section's own list box — rows are inserted straight into it, so anything else is a violated
    /// ownership assumption, not a case to walk past.
    private func tryScrollRowIntoView(_ row: OpaquePointer,
                                      ticksElapsed: Int) -> LinuxSidebarPolicy.ScrollRetry {
        guard let scroller = sidebarScroller,
              let adj = gtk_scrolled_window_get_vadjustment(scroller),
              let listBox = gtk_widget_get_parent(W(row)),
              gtk_widget_get_ancestor(listBox, gtk_list_box_get_type()) == listBox,
              gtk_widget_is_ancestor(listBox, W(sidebarBox)) != 0 else { return .giveUp }
        let height = Double(gtk_widget_get_height(W(row)))
        let decision = LinuxSidebarPolicy.scrollRetry(
            rowMapped: gtk_widget_get_mapped(W(row)) != 0, rowHeight: height,
            listBoxHeight: Double(gtk_widget_get_height(listBox)),
            rowInSidebar: gtk_widget_is_ancestor(W(row), W(sidebarBox)) != 0,
            ticksElapsed: ticksElapsed)
        guard decision == .scroll else { return decision }
        var origin = graphene_point_t()
        var translated = graphene_point_t()
        guard gtk_widget_compute_point(W(row), W(sidebarBox), &origin, &translated) != 0 else { return .giveUp }
        guard let offset = LinuxSidebarPolicy.scrollOffset(
            rowY: Double(translated.y), rowHeight: height,
            value: gtk_adjustment_get_value(adj),
            pageSize: gtk_adjustment_get_page_size(adj)) else { return .scroll }
        gtk_adjustment_set_value(adj, offset)
        return .scroll
    }

    private func scheduleSidebarScrollRetry(row: OpaquePointer, generation: UInt64) {
        let context = SidebarScrollRetryContext(controller: self, row: row, generation: generation)
        let callbackID = gtk_widget_add_tick_callback(
            W(row), sidebarScrollRetryTick, Unmanaged.passRetained(context).toOpaque(),
            releaseSidebarScrollRetryTick)
        sidebarRuntime.scrollRetry.setCallback(callbackID, row: row, generation: generation)
    }

    /// One frame's retry. Never removes the callback itself — returning `G_SOURCE_REMOVE` is what GTK
    /// takes as the removal, and calling the API from inside the callback would double-remove.
    func retrySidebarScroll(_ context: SidebarScrollRetryContext) -> gboolean {
        guard sidebarRuntime.scrollRetry.matches(row: context.row,
                                                 generation: context.generation) else { return 0 }
        context.ticks += 1
        guard tryScrollRowIntoView(context.row, ticksElapsed: context.ticks) == .wait else {
            sidebarRuntime.scrollRetry.complete(generation: context.generation)
            return 0
        }
        return 1
    }

    func closeSession(_ id: UUID) {
        store.closeSession(id)
        reconcile()
    }
    func requestCloseSession(_ id: UUID, closingCoversFirst: Bool = true) {
        if closingCoversFirst, id == store.selectedSessionID {
            if quickVisible {
                setQuick(false)
                return
            }
            if let session = store.session(withID: id), session.content != .page,
               session.hudActive || session.coverOverlayVisible {
                closeOverlay(id)
                return
            }
            if store.session(withID: id)?.scratchActive == true {
                toggleScratchRespectingHost(id)
                reconcile()
                updateToggleIcons()
                return
            }
            if closeFocusedPaneOverlay(id) { return }
        }
        guard linuxSettingsStore().load().confirmCloseSession ?? false else {
            closeSessionFromGUI(id)
            return
        }
        pendingCloseSession = id
        let name = store.session(withID: id)?.displayName ?? "this session"
        let dialog = OpaquePointer("Close Session?".withCString { h in
            "This closes \(name), ending its running shell.".withCString { b in adw_alert_dialog_new(h, b) }
        })
        attachControllerContext(to: dialog, windowID: windowID)
        "cancel".withCString { i in "Cancel".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "close".withCString { i in "Close".withCString { l in adw_alert_dialog_add_response(cast(dialog), i, l) } }
        "close".withCString { adw_alert_dialog_set_response_appearance(cast(dialog), $0, ADW_RESPONSE_DESTRUCTIVE) }
        "cancel".withCString { adw_alert_dialog_set_close_response(cast(dialog), $0) }
        connect(dialog, "response", unsafeBitCast(onCloseSessionResponse as @convention(c) (
            OpaquePointer?, UnsafePointer<CChar>?, gpointer?) -> Void, to: GCallback.self))
        adw_dialog_present(cast(dialog), W(window))
    }

    func confirmSessionClose(_ response: String) {
        defer { pendingCloseSession = nil }
        guard response == "close", let id = pendingCloseSession else { return }
        closeSessionFromGUI(id)
    }
    /// The primary pane's shell exited. Mirrors macOS: if a split pane is alive the session SURVIVES,
    /// promoted to that single pane (a primary exit must never destroy the live split shell); with no
    /// split the session closes. `AppStore.closePrimaryPane` decides promote-vs-close.
    func closePrimaryPane(_ id: UUID, alreadyFinalized: UUID? = nil) {
        // Capture the survivor (the split pane) before the store clears the session's split flags.
        if dashboard.isOpen { dashboard.promoteSplitMember(session: id) }
        let survivor = splitSurfaces[id]
        let survivorHost = splitPaneHosts[id]
        let survivorOverlay = rightOverlaySurfaces[id]; let survivorWash = rightOverlayWashes[id]
        let survivorWashProvider = rightOverlayWashProviders[id]
        let zoomTarget = suspendTerminalZoomForPrimaryPanePromotion(id)
        let prior = surfaces[id]?.backedByZmx == true ? gZmxForegroundResolver?.freshSnapshot(timeout: 1)?.leaders : nil
        let exit = store.closePrimaryPane(id, alreadyFinalized: alreadyFinalized)
        if exit == .respawned {
            respawnPrimaryAdapters(id, prior: prior)
            return
        }
        // A split hidden since a Live relaunch has a daemon but no surface; rebuilding the session's widgets gives the
        // promoted identity a primary that attaches to that daemon.
        if exit == .promoted, survivor == nil, store.session(withID: id) != nil {
            removeSession(id)
            reconcile()
            resumeTerminalZoomAfterPrimaryPanePromotion(zoomTarget)
            return
        }
        guard store.session(withID: id) != nil, let survivor, let survivorHost,
              let paned = sessionPanes[id] else {
            reconcile()   // no split → the store closed the session; reconcile drops its widgets
            return
        }
        // The store already freed the dead primary's ghostty surface; teardown never touches its glArea.
        // GtkPaned gives the survivor, which never moves, the full allocation.
        collapseSplit(paned, dropping: primaryPaneHosts[id], showing: survivorHost)
        surfaces[id] = survivor
        splitSurfaces[id] = nil
        primaryPaneHosts[id] = survivorHost
        splitPaneHosts[id] = nil
        leftOverlaySurfaces[id] = survivorOverlay; rightOverlaySurfaces[id] = nil
        leftOverlayWashes[id] = survivorWash; rightOverlayWashes[id] = nil
        leftOverlayWashProviders[id] = survivorWashProvider; rightOverlayWashProviders[id] = nil
        survivor.promoteToPrimaryPane()
        survivor.queueRender()
        survivor.refresh()
        if store.selectedSessionID == id {
            survivor.grabFocus()
        }
        reconcile()
        resumeTerminalZoomAfterPrimaryPanePromotion(zoomTarget)
    }
    /// Swap the split/scratch title-bar toggles to their `.fill` variant when the active session has that
    /// mode on (mirrors the macOS active-state icons). Called whenever the active session or its state
    /// changes.
    func updateToggleIcons() {
        let s = store.activeSession
        let splitOn = s?.hasSplit == true
        let scratchOn = s?.scratchActive == true
        if let b = splitToggleBtn { gtk_button_set_icon_name(cast(b), splitOn ? "agterm-split-fill-symbolic" : "agterm-split-symbolic") }
        if let b = scratchToggleBtn { gtk_button_set_icon_name(cast(b), scratchOn ? "agterm-scratch-fill-symbolic" : "agterm-scratch-symbolic") }
    }

    /// Show/hide the window-level quick terminal — a percent-sized card centered over the window content
    /// below the header, running a login shell, kept alive when hidden, recreated after its shell exits.
    /// The control `quick` arm and Ctrl+` both drive it.
    func setQuick(_ visible: Bool) {
        if !visible, terminalZoom.target == .quick { setTerminalZoom(.off, target: .quick) }
        if quickFrame == nil, visible, let overlay = deckOverlay {
            // Upstream's detached Quick Terminal is app-level, so the shared environment intentionally
            // omits a window id. Linux keeps Quick Terminal inside its owning window and must retain that
            // context so untargeted control commands from its shell resolve back to the visible owner.
            var environment = SurfaceEnvironment.quickTerminal(
                socketPath: gControlServer.resolvedSocketPath,
                programVersion: LinuxAppMetadata.version)
            environment["AGTERM_WINDOW_ID"] = windowID.uuidString
            let q = GhosttySurface(sessionID: UUID(), cwd: Self.quickTerminalCwd(activeSession: store.activeSession),
                                   env: environment,
                                   controller: self, role: .quick, reportsPaneState: false)
            q.onExit = { [weak self] in self?.closeQuick() }
            // A floating card panel over the FULL window content: rounded + shadowed by .agterm-quick
            // (app priority, overriding Adwaita "card"), sized as a PERCENTAGE of the window content below
            // the header (sidebar + deck visible around it) by the deck overlay's get-child-position
            // handler, which re-measures on every layout pass so the card tracks a live window resize and
            // hidden-toolbar mode. FILL + no margins is load-bearing there: gtk_widget_size_allocate
            // re-applies align and margins INSIDE the rectangle that handler returns.
            let frame = OpaquePointer(gtk_frame_new(nil))
            gtk_widget_add_css_class(W(frame), "card")
            gtk_widget_add_css_class(W(frame), "agterm-quick")   // opaque backing + border, radius, shadow
            var property = GTK_ACCESSIBLE_PROPERTY_LABEL
            var value = GValue()
            gtk_accessible_property_init_value(property, &value)
            "Quick terminal".withCString { g_value_set_string(&value, $0) }
            gtk_accessible_update_property_value(frame, 1, &property, &value)
            g_value_unset(&value)
            gtk_widget_set_overflow(W(frame), GTK_OVERFLOW_HIDDEN)   // clip GL child to the rounded card; see LinuxQuickCardPolicy
            gtk_widget_set_halign(W(frame), GTK_ALIGN_FILL)
            gtk_widget_set_valign(W(frame), GTK_ALIGN_FILL)
            gtk_frame_set_child(cast(frame), W(q.rootWidget))
            quickFrame = frame
            quickSurface = q
            gtk_overlay_add_overlay(overlay, W(frame))
        }
        guard quickFrame != nil else { return }
        quickVisible = visible
        applyQuickFrameVisibility()
        updateAllPaneDimming()
        if quickFramePresented {
            quickSurface?.grabFocus(supersedingPopoverCapture: true)
        } else {
            refocusIfStranded()
        }
    }

    func toggleQuick() { setQuick(!quickVisible) }

    /// The quick shell exited: tear it down (a fresh one spawns on next show).
    func closeQuick() {
        // Clear the zoom target BEFORE freeing the surface it points at.
        if terminalZoom.target == .quick { setTerminalZoom(.off, target: .quick) }
        if let frame = quickFrame, let overlay = deckOverlay { gtk_overlay_remove_overlay(overlay, W(frame)) }
        quickSurface?.teardown()
        quickFrame = nil
        quickSurface = nil
        quickVisible = false
        updateAllPaneDimming()
        refocusIfStranded()
    }

    func toggleFlagActive() {
        guard let id = store.selectedSessionID, let session = store.session(withID: id) else { return }
        setFlagsFromGUI([id], on: !session.flagged)
        syncSidebar()
        syncSidebarSelection()
    }

    func toggleFlaggedView() {
        store.setSidebarMode(store.sidebarMode == .tree ? .flagged : .tree)
        syncSidebar()
        syncSidebarSelection()
    }

    /// Unflag every session (the palette "Clear Flagged" + the `session.flag clear` control mode).
    func clearFlagged() {
        store.clearFlags()
        syncSidebar()
    }

    /// Expand every workspace (show all sessions) — the palette + `sidebar.expand` control arm.
    func expandWorkspaces() {
        setWorkspacesExpanded(Set(store.workspaces.map(\.id)))
        syncSidebar()
    }

    /// Toggle one workspace's collapsed state — the sidebar header disclosure triangle.
    func toggleWorkspaceCollapse(_ data: gpointer?) {
        guard let data, let wsID = workspaceDiscButtons[OpaquePointer(data)] else { return }
        cancelPendingWorkspaceToggle()
        setWorkspaceExpanded(wsID, expanded: !isWorkspaceEffectivelyExpanded(wsID))
        syncSidebar()
    }

    /// Collapse every workspace except the active one to a header — the palette + `sidebar.collapse` arm.
    func collapseOtherWorkspaces() {
        let expanded = store.currentWorkspaceID.map { Set([$0]) } ?? []
        setWorkspacesExpanded(expanded)
        syncSidebar()
        syncSidebarSelection()
    }

    /// Typing clears blocked/completed status; Escape or bare Ctrl-C also clears active status.
    func clearAttentionStatus(_ id: UUID, pane: StatusPane, keystroke: StatusKeystroke) {
        physicalPaneInput(id, pane: pane, keystroke: keystroke)
        syncSidebar()
    }
    /// Reset the active session's agent status to idle (the palette "Clear Status", GUI half of
    /// `session.status idle`).
    func clearActiveStatus() {
        guard let id = store.selectedSessionID else { return }
        store.clearStatus(id)
        syncSidebar()
    }

    /// Move the active session to another workspace (the palette "Move Session to <ws>").
    func moveActiveSession(to workspaceID: UUID) {
        guard let id = store.selectedSessionID else { return }
        moveSessionRespectingHost(id, toWorkspace: workspaceID)
        reconcile()
    }

    /// Rename the selected session (Ctrl+Shift+R / palette) — same inline path as a double-click.
    func startRenameActive() {
        if let id = store.selectedSessionID { beginRename(id: id, isWorkspace: false) }
    }

    /// Enter inline-rename for a session/workspace: render its name as a GtkEntry (the sync swaps the
    /// label for an entry when the id matches `renaming`), then focus + select-all the entry.
    func beginRename(id: UUID, isWorkspace: Bool) {
        if isWorkspace { cancelPendingWorkspaceToggle() }
        if renaming == nil { suppressAutoFollow() }
        renaming = isWorkspace ? .workspace(id) : .session(id)
        syncSidebar()
        // An editor the user cannot reach is refused: a collapsed workspace keeps its rows in a hidden
        // list box (and a hidden sidebar unmaps every one of them), so no `activate`, focus-leave or
        // Escape can ever fire for an entry built there — `renaming`, and with it
        // `sidebarInteractionInProgress`, would stay pinned for the rest of the session. macOS declines
        // the same gesture: `SidebarRenameController.beginEditing` bails on `row(forItem:) < 0`.
        guard let e = renameEntry, gtk_widget_get_mapped(W(e)) != 0 else {
            renaming = nil
            renameEntry = nil
            resumeAutoFollow()
            syncSidebar()   // swap the unreachable entry back to a label
            return
        }
        let entryAddress = Int(bitPattern: e)
        runOnMain { [weak self] in MainActor.assumeIsolated {
            // A cancel or row removal before this idle runs frees the entry; the address alone proves nothing.
            guard let entry = OpaquePointer(bitPattern: entryAddress), self?.renameEntry == entry else { return }
            _ = gtk_widget_grab_focus(W(entry))
            gtk_editable_select_region(entry, 0, -1)
        } }
    }

    /// Double-click on a name label → begin its inline rename.
    func beginRenameFromLabel(_ data: gpointer?) {
        guard let data, let target = nameLabels[OpaquePointer(data)] else { return }
        beginRename(id: target.id, isWorkspace: target.isWorkspace)
    }

    /// Commit the inline rename (Enter or focus-out). `renaming` is cleared first so the focus-out the
    /// swap back to a label triggers can't double-commit.
    func commitInlineRename(_ entryRaw: UnsafeMutableRawPointer?) {
        guard let entryRaw, let target = renaming else { return }   // already committed → no-op
        let entry = OpaquePointer(entryRaw)
        let text = gtk_editable_get_text(entry).map { String(cString: $0) } ?? ""
        renaming = nil
        renameEntry = nil
        resumeAutoFollow()
        if !text.isEmpty {
            renameRowFromGUI(target.id, isWorkspace: target.isWorkspace, to: text)
        }
        runOnMain { [weak self] in MainActor.assumeIsolated { self?.rebuildAfterRename() } }
    }
    /// The ENTER commit fires while the rename entry still holds focus, and the rebuild destroys it.
    func rebuildAfterRename() { syncSidebar(); syncSidebarSelection(); updateTitle(); refocusIfStranded() }

    func cancelInlineRename() {
        guard renaming != nil else { return }
        renaming = nil
        renameEntry = nil
        resumeAutoFollow()
        rebuildAfterRename()
        sessionFocusTarget()?.grabFocus(supersedingPopoverCapture: true)
    }

    /// A name label (session or workspace) when not renaming: a plain GtkLabel that selects on single
    /// click (the row/header handles that) and enters rename on DOUBLE click — or a focused GtkEntry when
    /// this id is being renamed.
    func makeNameWidget(id: UUID, text: String, isWorkspace: Bool) -> OpaquePointer? {
        if renaming?.id == id {
            guard let entry = op(gtk_entry_new()) else { return nil }
            text.withCString { gtk_editable_set_text(entry, $0) }
            gtk_widget_set_hexpand(W(entry), 1)
            gtk_entry_set_alignment(UnsafeMutablePointer<GtkEntry>(entry), 0)
            gtk_widget_add_css_class(W(entry), "agterm-rename")   // label geometry; LinuxSidebarPolicy.sidebarRenameCSS
            renameEntry = entry
            connect(entry, "activate", unsafeBitCast(onRenameCommit as @convention(c) (OpaquePointer?, gpointer?) -> Void, to: GCallback.self), RAW(entry))
            let kc = gtk_event_controller_key_new()
            connect(kc, "key-pressed", unsafeBitCast(onRenameKey as @convention(c) (OpaquePointer?, UInt32, UInt32, UInt32, gpointer?) -> gboolean, to: GCallback.self))
            gtk_widget_add_controller(W(entry), kc)
            let fc = gtk_event_controller_focus_new()
            connect(fc, "leave", unsafeBitCast(onRenameCommit as @convention(c) (OpaquePointer?, gpointer?) -> Void, to: GCallback.self), RAW(entry))
            gtk_widget_add_controller(W(entry), fc)
            return entry
        }
        guard let label = op(gtk_label_new(text)) else { return nil }
        gtk_label_set_xalign(label, 0)
        gtk_widget_set_hexpand(W(label), 1)
        gtk_label_set_ellipsize(label, PANGO_ELLIPSIZE_END)
        text.withCString { gtk_widget_set_tooltip_text(W(label), $0) }
        nameLabels[label] = (id, isWorkspace)
        let dbl = gtk_gesture_click_new()
        gtk_gesture_single_set_button(dbl, 1)   // left double-click only; right-click goes to the context menu
        connect(dbl, "pressed", unsafeBitCast(onNameDoubleClick as @convention(c) (OpaquePointer?, Int32, Double, Double, gpointer?) -> Void, to: GCallback.self), RAW(label))
        gtk_widget_add_controller(W(label), dbl)
        return label
    }

    func reorderActiveSession(_ dir: ReorderDirection) {
        guard let id = store.selectedSessionID else { return }
        reorderSessionRespectingHost(id, dir)
        syncSidebar(preferMoving: [id])
        syncSidebarSelection()
    }

    /// Move the active workspace up/down in the sidebar (the GUI half of the `workspace.move` control arm).
    func reorderActiveWorkspace(_ dir: ReorderDirection) {
        guard let id = store.currentWorkspaceID else { return }
        reorderWorkspaceRespectingHost(id, dir)
        syncSidebar(preferMoving: [id])
        syncSidebarSelection()
    }

    func toggleSplit(axis: SplitAxis? = nil) {
        guard let id = store.selectedSessionID, let session = store.session(withID: id),
              !session.fullOverlayVisible else { return }
        if session.scratchActive {
            toggleScratchRespectingHost(id)
            reconcile(); updateToggleIcons()
            sessionFocusTarget(for: id)?.grabFocus(supersedingPopoverCapture: true)
            return
        }
        toggleSplitRespectingHost(id, axis: axis)
        reconcile(syncSidebar: false)
        updateToggleIcons()
        sessionFocusTarget(for: id)?.grabFocus(supersedingPopoverCapture: true)
    }

    func closeSplitPane(_ id: UUID, alreadyFinalized: UUID? = nil) {
        guard store.session(withID: id)?.splitSurface != nil else {
            return closePrimaryPane(id, alreadyFinalized: alreadyFinalized)
        }
        store.closeSplitPane(id, alreadyFinalized: alreadyFinalized)
        reconcile()
        if store.selectedSessionID == id {
            sessionFocusTarget(for: id, wantSplit: false)?.grabFocus()
        }
    }

    func toggleScratch() {
        guard let id = store.selectedSessionID else { return }
        toggleScratchRespectingHost(id)
        reconcile()
        updateToggleIcons()
    }

    /// Focus the active session's primary or split pane — the MODEL entry point, for role-named callers.
    func focusPane(wantSplit: Bool) {
        guard let id = store.selectedSessionID, store.session(withID: id)?.hasSplit == true else { return }
        sessionFocusTarget(for: id, wantSplit: wantSplit)?.grabFocus(supersedingPopoverCapture: true)
    }

    /// PHYSICAL: the arrow keys and `focusLeftPane`/`focusRightPane` name a direction on screen, so this
    /// follows the paned slots, which invert after a promotion ([[libghostty]]).
    func focusPane(left: Bool) {
        guard let id = store.selectedSessionID else { return }
        focusPane(wantSplit: primaryInEndSlot(id) ? left : !left)
    }

    /// Show a persistent, centered message when the GtkGLArea can't create a GL context (VM/headless/
    /// llvmpipe-less/Wayland-no-GL) — the terminal can't render, so explain it instead of a blank pane.
    func showGLError() {
        guard let overlay = deckOverlay, glErrorLabel == nil else { return }
        let presentation = LinuxSurfaceFailurePresentation.resolve(.glContext, role: .main)
        guard presentation.scope == .displayWide,
              let label = op(gtk_label_new(presentation.message)) else { return }
        gtk_label_set_justify(label, GTK_JUSTIFY_CENTER)
        gtk_label_set_wrap(label, 1)
        gtk_widget_set_halign(W(label), GTK_ALIGN_CENTER)
        gtk_widget_set_valign(W(label), GTK_ALIGN_CENTER)
        gtk_widget_add_css_class(W(label), "agterm-gl-error")
        glErrorLabel = label
        gtk_overlay_add_overlay(overlay, W(label))
    }

    /// Surface a transient banner (AdwToast) over the window content — keymap/config parse diagnostics
    /// and other non-modal alerts. No-op before the content (and its toast overlay) is built.
    func showToast(_ message: String) {
        guard let overlay = toastOverlay else { return }
        message.withCString { adw_toast_overlay_add_toast(overlay, adw_toast_new($0)) }
    }

    func closeScratch(_ id: UUID) {
        store.closeScratch(id)
        reconcile()
    }

    nonisolated static var systemIsDark: Bool {
        adw_style_manager_get_dark(adw_style_manager_get_default()) != 0
    }

    /// The theme currently rendered for the live system appearance.
    var currentTheme: String? { linuxSettingsStore().load().activeTheme(isDark: Self.systemIsDark) }

    /// Reload ghostty config (re-reads ~/.config/ghostty + the persisted theme) into every
    /// live surface — the control `config.reload`, no restart needed.
    func reloadConfig() { applySettings(linuxSettingsStore().load()) }

    /// Bundled ghostty theme names (the file names in the resolved themes dir).
    nonisolated static func bundledThemes() -> [String] {
        var names = themesDir().map { ThemeCatalog.names(in: $0).filter { $0 != ".agterm-resource-manifest" } } ?? []
        if !names.contains(AppSettings.defaultTheme) {
            names.append(AppSettings.defaultTheme)
        }
        return names.sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }
    }

    /// The ghostty config lines for `settings`, with the seeded `agterm` default theme INLINED when it
    /// isn't a findable theme file — Linux ships none of its own ghostty resources, so it falls back to
    /// the system themes dir, which doesn't carry `agterm`. Without this the default look silently
    /// degrades to ghostty's built-in default. macOS stages the theme file, so this would be a no-op there.
    nonisolated static func ghosttyLines(for settings: AppSettings, isDark: Bool) -> [String] {
        var rendered = settings
        if settings.followSystemAppearance == true {
            rendered.theme = settings.activeTheme(isDark: isDark)
            rendered.darkTheme = nil
            rendered.followSystemAppearance = nil
        }
        var lines = rendered.ghosttyConfigLines()
        if let opacity = settings.backgroundOpacity, opacity < 1 {
            lines.removeAll { $0.hasPrefix("background-opacity = ") }
            lines.append("background-opacity = \(min(1, max(0, opacity)))")
        }
        if rendered.theme == AppSettings.defaultTheme, themeFileLines(for: AppSettings.defaultTheme) == nil {
            lines.removeAll { $0 == "theme = \(AppSettings.defaultTheme)" }
            lines.append(contentsOf: AppSettings.agtermThemeLines)
        } else if let theme = rendered.theme, let themeLines = themeFileLines(for: theme) {
            // libghostty's `theme = <name>` resolution is a no-op in the embedded `-Dapp-runtime=none`
            // build (it doesn't search GHOSTTY_RESOURCES_DIR), so a named theme never reached the surface
            // — only the default worked, because it inlines its colors. Inline the theme FILE's own config
            // lines instead (a theme file IS a ghostty config snippet), which actually applies it.
            lines.removeAll { $0 == "theme = \(theme)" }
            lines.append(contentsOf: themeLines)
        }
        return lines
    }

    /// The raw config lines of a bundled theme file (palette/background/foreground/cursor/…), resolved
    /// through the same themes dir as the picker; nil if the theme isn't a findable file (then the
    /// `theme = <name>` line stays and ghostty's default colors remain).
    nonisolated static func themeFileLines(for theme: String) -> [String]? {
        guard let dir = themesDir() else { return nil }
        let path = (dir as NSString).appendingPathComponent(theme)
        guard let content = try? String(contentsOfFile: path, encoding: .utf8) else { return nil }
        let lines = content.split(separator: "\n", omittingEmptySubsequences: true)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty && !$0.hasPrefix("#") }
        return lines.isEmpty ? nil : lines
    }

    /// The ghostty themes dir, resolved through the SAME `GhosttyResourceResolver` + candidate list that
    /// sets `GHOSTTY_RESOURCES_DIR` (themes live under `<resources>/themes`); a system themes-only dir is
    /// the last-ditch fallback for installs that ship themes without the full resources.
    nonisolated static func themesDir() -> String? {
        let resolver = GhosttyResourceResolver(candidates: ghosttyResourceCandidates(),
                                               fileExists: { FileManager.default.fileExists(atPath: $0) })
        if let dir = resolver.resolve() {
            let themes = (dir as NSString).appendingPathComponent("themes")
            if FileManager.default.fileExists(atPath: themes) { return themes }
        }
        return ["/usr/share/ghostty/themes", "/usr/local/share/ghostty/themes"]
            .first { FileManager.default.fileExists(atPath: $0) }
    }

    /// A given theme's chrome colors (shared resolver), with the inline `agterm` lines as the fallback
    /// for the seeded default that isn't a findable theme file.
    nonisolated static func themeColors(for theme: String?) -> ThemeColors {
        // The agterm default isn't a findable file → fall back to its inline lines; any OTHER missing
        // theme falls back to no tint (keep the Adwaita chrome) rather than borrowing agterm's colors.
        let fallback = (theme == AppSettings.defaultTheme) ? AppSettings.agtermThemeLines : []
        return ThemeColorResolver.colors(forTheme: theme, themesDir: themesDir(), fallbackLines: fallback)
    }

    static var sidebarThemeProvider: OpaquePointer?

    /// Theme the WHOLE window chrome — header bars, content area, popovers, and the sidebar — to the
    /// terminal theme, so a theme change (and the live picker preview) re-colors the entire window, not
    /// just the terminal. Display-wide provider above the app CSS, re-applied on every theme/preview; a
    /// theme with no background drops the override so the Adwaita defaults return.
    func applyWindowThemeColors(for theme: String?, resolvedColors: ThemeColors? = nil) {
        guard let display = gdk_display_get_default() else { return }
        let colors = resolvedColors ?? Self.themeColors(for: theme)
        guard let themeBg = colors.background else {
            if let p = Self.sidebarThemeProvider {   // default theme → restore Adwaita's own chrome
                gtk_style_context_remove_provider_for_display(display, p)
                Self.sidebarThemeProvider = nil
            }
            return
        }
        let fg = colors.foreground ?? (LinuxChromePalette.luminance(themeBg) < 0.18 ? "#FFFFFF" : "#000000")
        let fallbackColors = Self.themeColors(for: theme)
        // The Sidebar Tint setting now washes the whole chrome, which the sidebar shares with the header
        // bars and the gaps between panes.
        let settings = linuxSettingsStore().load()
        let shift = settings.sidebarBackgroundShift ?? AppSettings.defaultSidebarBackgroundShift
        let palette = LinuxChromePalette(
            background: themeBg, foreground: fg, accent: colors.accent ?? fallbackColors.accent,
            chromeShift: AppSettings.sidebarShiftAmount(strength: shift))
        let shape = LinuxChromeShape(style: settings.effectiveCornerStyle, hyprlandRounding: { LinuxHyprland.rounding() })
        let css = ThemeColorResolver.windowThemeCSS(palette, shape: shape, paneEdge: colors.splitDivider,
                                                   cssVariables: gtk_get_minor_version() >= 16)
        if Self.sidebarThemeProvider == nil {
            let provider = OpaquePointer(gtk_css_provider_new())
            Self.sidebarThemeProvider = provider
            gtk_style_context_add_provider_for_display(display, provider, 650)   // above the app CSS (600)
        }
        if let provider = Self.sidebarThemeProvider {
            css.withCString { gtk_css_provider_load_from_string(cast(provider), $0) }
        }
    }
    /// Re-theme the chrome (window build, settings change, config reload) to the theme currently in effect
    /// — the live theme-picker preview when one is up, else the persisted one; see
    /// `applyResolvedWindowThemeColors` in `GhosttyConfigTheme.swift`.
    func applySidebarThemeColor() { applyResolvedWindowThemeColors() }
}
