// The Linux control socket: a unix-domain socket that decodes one ControlRequest
// per connection and dispatches it onto the shared AppController/AppStore, writing
// one ControlResponse back. Mirrors the macOS ControlServer, but hops to the GTK
// main thread via g_idle (runOnMain) + a semaphore instead of DispatchQueue.main.
// The wire protocol (ControlProtocol) is shared from agtermCore; the Linux agtermctl wrapper lives in
// agterm-linux so Glibc socket code stays inside the Linux boundary.
import Foundation
import agtermCore
#if canImport(Glibc)
import Glibc
#endif

final class ControlServer: @unchecked Sendable {
    let path: String
    private var listenFD: Int32 = -1
    private var lockFD: Int32 = -1
    private var refused = false
    private static let maxLine = 1 << 20
    private static let readTimeoutMS: Int32 = 5_000
    static let unavailableSuffix = ".unavailable"

    private let logger = LinuxStructuredLogger(category: "ControlServer")
    @MainActor var openWorkTracking = 0
    @MainActor var originCatalogs: [UUID: OriginCatalog] = [:]
    @MainActor var originWindows: [CatalogWindowEntry]?
    @MainActor lazy var catalogStatusSettings = linuxSettingsStore().load()
    @MainActor var originEvidence = CatalogPaneEvidence()
    @MainActor var catalogStreams: [CatalogStream] = []
    @MainActor var catalogHeartbeat: Task<Void, Never>?
    @MainActor var nativeCatalogHeartbeat: (@MainActor () -> Void)?
    @MainActor lazy var heldBook = HeldQuestions()
    @MainActor var heldSweep: (@MainActor () -> Void)?
    @MainActor lazy var phonePush = makePhonePush()
    @MainActor lazy var presentationHub = PresentationHub(staleTimeout: 30)
    @MainActor lazy var mailRelay = PresentationMailRelay { [unowned self] in
        for id in presentationHub.subscribedSessions { gLibrary.store(forSession: id)?.publishPresentationMail(forSession: id) }
        for catalog in originCatalogs.values { catalog.markDirty() }
    }
    @MainActor var presentationStreams: [LinuxPresentationStream] = []
    @MainActor var presentationHeartbeatCancel: (@MainActor () -> Void)?
    @MainActor lazy var overlayJobs = OverlayJobs()
    @MainActor var overlayJobStreams: [String: LinuxOverlayJobStream] = [:]
    @MainActor var pendingJobCancels: Set<String> = []
    @MainActor let originEpoch = UUID().uuidString
    @MainActor var respawnGenerations: [UUID: [String: Int]] = [:]
    @MainActor var originRespawnWatches: [String: UUID] = [:]
    @MainActor var pageServeStreams: [UUID: LinuxPageServeStream] = [:]
    @MainActor lazy var snapshotBook = SnapshotOfferBook()
    @MainActor var pendingPageClaims: [String: PendingPageClaim] = [:]
    @MainActor var companionPageTokens: [String: CompanionPageToken] = [:]
    @MainActor var pendingCompanionClaims: [UUID: CompanionPageServing] = [:]
    @MainActor var companionPageStreams: [UUID: LinuxPageServeStream] = [:]
    private let setSocketPermissions: (String, Int32) -> Int32

    /// The socket path once actually bound (nil before bind / after a bind failure), so a spawned
    /// shell's `AGTERM_SOCKET` only advertises a socket that exists. Mirrors macOS `boundSocketPath`.
    var boundSocketPath: String? { listenFD >= 0 ? path : nil }
    var resolvedSocketPath: String { refused ? path + Self.unavailableSuffix : path }

    init(
        path: String? = nil,
        setSocketPermissions: ((String, Int32) -> Int32)? = nil
    ) {
        self.path = path ?? Self.defaultSocketPath()
        self.setSocketPermissions = setSocketPermissions ?? { path, _ in
            path.withCString { chmod($0, 0o600) }
        }
        _ = acquireOwnership()
    }

    static func defaultSocketPath() -> String {
        ControlResolve.socketPath(stateDir: ProcessInfo.processInfo.environment["AGTERM_STATE_DIR"],
                                  appSupport: PersistenceStore.defaultDirectory.path)
    }

    func start() {
        guard listenFD < 0 else { return }
        signal(SIGPIPE, SIG_IGN)
        guard path.utf8.count < 104 else {
            logger.notice("control socket path too long (\(path.utf8.count) bytes): \(path)")
            return
        }
        guard lockFD >= 0 || acquireOwnership() else { return }
        let fd = socket(AF_UNIX, Int32(SOCK_STREAM.rawValue), 0)
        guard fd >= 0 else {
            let reason = String(cString: strerror(errno))
            logger.notice("control socket() failed: \(reason)")
            return
        }

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = path.utf8CString
        withUnsafeMutablePointer(to: &addr.sun_path) { dst in
            dst.withMemoryRebound(to: CChar.self, capacity: bytes.count) { buf in
                bytes.withUnsafeBufferPointer { src in buf.update(from: src.baseAddress!, count: src.count) }
            }
        }
        unlink(path)
        let bound = withUnsafePointer(to: &addr) { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                bind(fd, sa, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard bound == 0 else {
            let reason = String(cString: strerror(errno))
            logger.notice("control bind(\(path)) failed: \(reason)")
            close(fd)
            return
        }
        // Secure the pathname before listen makes connections queueable. A permissive process umask can
        // otherwise leave a short cross-user connection window, and a failed chmod must never be ignored.
        guard setSocketPermissions(path, fd) == 0 else {
            let errorNumber = errno
            let reason = String(cString: strerror(errorNumber))
            logger.notice("control chmod(\(path), 0600) failed: \(reason)")
            close(fd)
            unlink(path)
            return
        }
        guard listen(fd, SOMAXCONN) == 0 else {
            let reason = String(cString: strerror(errno))
            logger.notice("control listen() failed: \(reason)")
            close(fd)
            unlink(path)
            return
        }
        listenFD = fd
        Thread.detachNewThread { [self] in acceptLoop(fd) }
        logger.notice("control socket at \(path)")
    }

    func stop() {
        defer { releaseOwnership() }
        guard listenFD >= 0 else { return }
        close(listenFD)
        listenFD = -1
        unlink(path)
    }

    private func acquireOwnership() -> Bool {
        let lockPath = path + ".lock"
        let fd = open(lockPath, O_CREAT | O_RDWR | O_CLOEXEC, 0o600)
        guard fd >= 0 else {
            let reason = String(cString: strerror(errno))
            logger.notice("control lock open(\(lockPath)) failed: \(reason)")
            return false
        }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            close(fd)
            refused = true
            logger.notice("control socket \(path) is already served by another instance — not binding")
            return false
        }
        lockFD = fd
        refused = false
        return true
    }

    private func releaseOwnership() {
        guard lockFD >= 0 else { return }
        close(lockFD)
        lockFD = -1
    }

    private func acceptLoop(_ fd: Int32) {
        while true {
            let conn = accept(fd, nil, nil)
            if conn < 0 {
                // a closed listener (stop()) makes accept fail — exit; EINTR (signal) / ECONNABORTED
                // are transient, so keep serving instead of dying. Mirrors the macOS accept loop.
                if errno == EBADF || errno == EINVAL { return }
                continue
            }
            Thread.detachNewThread { [self] in
                if !handle(conn) { close(conn) }
            }
        }
    }

    private func handle(_ conn: Int32) -> Bool {
        guard let line = readLine(conn) else { return false }
        let response: ControlResponse
        if let req = try? JSONDecoder().decode(ControlRequest.self, from: line) {
            if req.cmd == .catalogSubscribe { return handleCatalogSubscribe(conn) }
            if req.cmd == .zmxPresent {
                let reply = openPresentationOnMain(req.target)
                guard writeResponse(conn, reply), reply.ok,
                      let id = reply.result?.id.flatMap(UUID.init(uuidString:)) else { return false }
                adoptPresentationOnMain(conn, session: id)
                return true
            }
            if req.cmd == .sessionOverlayPageServe { return handlePageServe(conn, request: req) }
            if req.cmd == .sessionOverlayJobRun {
                let reply = claimOverlayJobOnMain(req.target, token: req.args?.token)
                let written = writeResponse(conn, reply)
                guard reply.ok, let job = reply.result?.id else { return false }
                guard written else {
                    abandonOverlayJobOnMain(job)
                    return false
                }
                adoptOverlayJobOnMain(conn, job: job)
                return true
            }
            response = performRequest(req)
        } else {
            response = ControlResponse(ok: false, error: "could not decode request")
        }
        _ = writeResponse(conn, response)
        return false
    }

    /// Only requests originating from a GUI action may add a visit to session history.
    func performRequest(_ request: ControlRequest, recordsHistory: Bool = false) -> ControlResponse {
        if request.cmd == .sessionOverlayPage { return readOverlayPage(request) }
        if request.cmd == .remoteList { return remoteList(request) }
        if request.cmd == .sessionPaste { return performPasteRequest(request) }
        if let response = performOriginRequest(request) { return response }
        if let response = performRemoteTextRequest(request) { return response }
        if let response = performAttachedRecent(request, recordsHistory: recordsHistory) { return response }
        if let response = performCatalogRequest(request, recordsHistory: recordsHistory) { return response }
        if request.cmd == .sessionRename, let response = renameOnOrigin(request) { return response }
        if let response = performAttachedRequest(request, recordsHistory: recordsHistory) { return response }
        if [.sessionCompanionNew, .sessionCompanionPage, .sessionCompanionDuplicate].contains(request.cmd) {
            return performCompanionRequest(request, recordsHistory: recordsHistory)
        }
        if request.cmd == .sessionRestart { return restartOnMain(request) }
        if request.cmd == .browserClear { return clearBrowserOnMain(request) }
        return Self.isRemoteZmxRequest(request) ? dispatchRemoteZmx(request, recordsHistory: recordsHistory) : dispatchOnMain(request)
    }

    private func performCompanionRequest(_ request: ControlRequest, recordsHistory: Bool) -> ControlResponse {
        let box = LinuxRemoteCompanionBox(), ready = DispatchSemaphore(value: 0)
        runOnMain {
            MainActor.assumeIsolated {
                defer { ready.signal() }
                switch Self.route(for: request) {
                case .failure(let error): box.response = ControlResponse(ok: false, error: error)
                case .controller(nil): box.response = ControlResponse(ok: false, error: "no controller")
                case .controller(let controller?):
                    switch controller.resolveSessionResponse(request.target) {
                    case .failure(let response): box.response = response
                    case .success(let id):
                        guard let row = controller.store.session(withID: id), let host = row.remoteHost else {
                            box.response = controller.handleControl(request)
                            return
                        }
                        box.response = LinuxControlDispatcher(actions: controller).dispatchCompanionCommand(request) { creation, select in
                            guard let origin = row.remotePresentation?.binding.remoteSessionID else {
                                return ControlResponse(ok: false, error: "the remote session is not attached")
                            }
                            let parent = controller.store.parent(of: row) ?? row
                            box.plan = LinuxRemoteCompanionPlan(request: creation, host: host, origin: origin,
                                parent: parent.id, parentOrigin: parent.remotePresentation?.binding.remoteSessionID ?? origin, select: select)
                            return ControlResponse(ok: true)
                        }
                    }
                }
            }
        }
        ready.wait()
        return box.plan.map { createRemoteCompanion($0, recordsHistory: recordsHistory) } ?? box.response
    }

    private func restartOnMain(_ request: ControlRequest) -> ControlResponse {
        let semaphore = DispatchSemaphore(value: 0)
        let box = ResponseBox()
        runOnMain {
            MainActor.assumeIsolated {
                switch Self.route(for: request) {
                case .controller(let controller?):
                    controller.restartPane(request) { box.value = $0; semaphore.signal() }
                case .controller(nil): box.value = ControlResponse(ok: false, error: "no controller"); semaphore.signal()
                case .failure(let error): box.value = ControlResponse(ok: false, error: error); semaphore.signal()
                }
            }
        }
        semaphore.wait()
        return box.value
    }

    private func clearBrowserOnMain(_ request: ControlRequest) -> ControlResponse {
        if request.target != nil || request.args?.window != nil {
            return ControlResponse(ok: false, error: "browser.clear takes no target or --window")
        }
        let semaphore = DispatchSemaphore(value: 0)
        let box = ResponseBox()
        runOnMain {
            MainActor.assumeIsolated {
                LinuxBrowserStore.shared.clear { response in
                    box.value = response
                    semaphore.signal()
                }
            }
        }
        semaphore.wait()
        return box.value
    }

    func writeResponse(_ conn: Int32, _ response: ControlResponse) -> Bool {
        guard var data = try? JSONEncoder().encode(response) else { return false }
        data.append(0x0A)
        return writeAll(conn, data)
    }

    private static func isRemoteZmxRequest(_ request: ControlRequest) -> Bool {
        request.cmd == .zmxAttach || request.cmd == .zmxAttachGroup
            || (request.cmd == .zmxTree
                && request.args?.host?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)
    }

    /// SSH waits on a per-connection worker, never GTK's main thread and never the listener thread.
    private func dispatchRemoteZmx(_ request: ControlRequest, recordsHistory: Bool) -> ControlResponse {
        Self.dispatchRemoteZmx(request, readTree: readRemoteTree(host:)) { host, session, tree, window in
            let workspace = try? ControlDispatcher.attachWorkspace(request.args).get()
            return request.cmd == .zmxAttachGroup
                ? self.attachRemoteGroup(host: host, session: session, tree: tree, window: window, workspace: workspace, recordsHistory: recordsHistory)
                : self.attachRemoteOnMain(host: host, session: session, tree: tree, window: window, workspace: workspace, recordsHistory: recordsHistory)
        }
    }

    /// Validates and trims like the shared dispatcher, before any ssh call.
    static func dispatchRemoteZmx(
        _ request: ControlRequest, readTree: (String) -> ControlResponse,
        attach: (_ host: String, _ session: String, _ tree: ControlRemoteTree, _ window: String?) -> ControlResponse
    ) -> ControlResponse {
        guard let host = request.args?.host?.linuxTrimmedOrNil else {
            return ControlResponse(ok: false, error: request.cmd == .zmxTree
                ? "invalid host" : "\(request.cmd.rawValue) requires a host")
        }
        guard request.cmd == .zmxAttach || request.cmd == .zmxAttachGroup else { return readTree(host) }
        if case .failure(let rejection) = ControlDispatcher.attachWorkspace(request.args) {
            return ControlResponse(ok: false, error: rejection.message)
        }
        guard let remoteID = request.target?.linuxTrimmedOrNil else {
            return ControlResponse(ok: false, error: "\(request.cmd.rawValue) requires a remote session")
        }
        guard isPlainRemoteToken(remoteID) else {
            return ControlResponse(ok: false, error: "invalid remote session")
        }
        let tree = readTree(host)
        guard tree.ok, let remote = tree.result?.remote else { return tree }
        return attach(host, remoteID, remote, request.args?.window?.linuxTrimmedOrNil)
    }

    func readRemoteTree(host: String) -> ControlResponse {
        let argv: [String]
        do {
            argv = try RemoteSession.treeCommand(host: host)
        } catch {
            return ControlResponse(ok: false, error: "invalid host")
        }
        let result = LinuxRemoteCommand.run(argv, deadline: LinuxRemoteCommand.treeDeadline)
        guard result.status == 0 else {
            let stderr = result.stderr.trimmingCharacters(in: .whitespacesAndNewlines)
            let detail = RemoteTreeMerger.remoteError(stdout: result.stdout) ?? (stderr.isEmpty ? nil : stderr)
            return ControlResponse(ok: false, error: detail ?? "the remote command failed on \(host)")
        }
        do {
            let decoded = try RemoteTreeMerger.decode(stdout: result.stdout)
            let stamped = decoded.stamped(host: host)
            return ControlResponse(ok: true, result: ControlResult(remote: stamped))
        } catch let error as RemoteTreeMerger.MergeError {
            return ControlResponse(ok: false, error: error.message)
        } catch {
            return ControlResponse(ok: false, error: "the remote answer could not be read")
        }
    }

    func attachRemoteOnMain(
        host: String, session: String, tree: ControlRemoteTree, window: String?, workspace: ControlAttachWorkspace? = nil,
        select: Bool = true, recordsHistory: Bool = false
    ) -> ControlResponse {
        if let remote = tree.sessions.first(where: { $0.id == session && $0.content == "page" }) {
            return attachRemotePageRow(remote, tree: tree, host: host, window: window, workspace: workspace, select: select)
        }
        let sem = DispatchSemaphore(value: 0)
        let box = ResponseBox()
        runOnMain {
            MainActor.assumeIsolated {
                let controller: AppController?
                if let window {
                    switch gLibrary?.resolveWindow(window) {
                    case .resolved(let id): controller = gWindows[id]
                    case .ambiguous(let hits):
                        box.value = ControlResponse(ok: false,
                            error: ControlResolve.ambiguousMessage(noun: "window", target: window, hits: hits))
                        sem.signal()
                        return
                    case .notFound, nil:
                        box.value = ControlResponse(ok: false,
                            error: ControlResolve.notFoundMessage(noun: "window", target: window))
                        sem.signal()
                        return
                    }
                } else {
                    controller = gController
                }
                box.value = controller?.attachRemoteSession(host: host, session: session, tree: tree, select: select,
                                                          workspaceTarget: workspace, recordsHistory: recordsHistory)
                    ?? ControlResponse(ok: false, error: "window not open")
                sem.signal()
            }
        }
        sem.wait()
        return box.value
    }

    private static func isPlainRemoteToken(_ value: String) -> Bool {
        !value.isEmpty && !value.unicodeScalars.contains {
            $0.properties.isWhitespace || $0.value < 0x20 || $0.value == 0x7f
        }
    }

    /// Run the dispatch on the GTK main thread and block until it returns.
    private func dispatchOnMain(_ req: ControlRequest) -> ControlResponse {
        let sem = DispatchSemaphore(value: 0)
        let box = ResponseBox()
        runOnMain {
            MainActor.assumeIsolated {
                box.value = Self.route(for: req).response(for: req)
                sem.signal()
            }
        }
        sem.wait()
        return box.value
    }

    enum ControllerRoute {
        case controller(AppController?)
        case failure(String)

        @MainActor func response(for req: ControlRequest) -> ControlResponse {
            switch self {
            case .controller(let controller):
                guard let controller else { return ControlResponse(ok: false, error: "no controller") }
                let response = controller.handleControl(req)
                // `createSession` also serves origin requests, whose daemons `prepareOriginPanes` starts.
                if req.cmd == .sessionNew, let id = response.result?.id.flatMap(UUID.init(uuidString:)) {
                    controller.startInBackground(id)
                }
                return response
            case .failure(let error):
                return ControlResponse(ok: false, error: error)
            }
        }
    }

    @MainActor static func route(for req: ControlRequest) -> ControllerRoute {
        let placement = req.cmd == .windowRemoteReconnect ? req.target : req.args?.window
        if let window = placement, !window.isEmpty {
            guard let library = gLibrary else {
                return .failure("window not open")
            }
            let id: UUID
            switch library.resolveWindow(window) {
            case .resolved(let resolved):
                id = resolved
            case .ambiguous(let hits):
                return .failure(ControlResolve.ambiguousMessage(noun: "window", target: window, hits: hits))
            case .notFound:
                return .failure(ControlResolve.notFoundMessage(noun: "window", target: window))
            }
            guard let controller = gWindows[id] else {
                return .failure("window not open")
            }
            return .controller(controller)
        }
        switch req.cmd {
        case .sessionCompanionNew, .sessionCompanionPage, .sessionCompanionDuplicate, .sessionCompanionPageAttach,
             .sessionPage, .sessionCompanionConvert, .sessionCompanionMove, .sessionCompanionPromote, .sessionTerminate, .sessionUndo, .sessionRemoteNew,
             .sessionCollapse, .sessionExpand, .sessionTint,
             .sessionOverlayHide, .sessionOverlayShow, .sessionOverlayToggle,
             .sessionSnooze, .sessionUnsnooze, .sessionOverlayPage, .keymapRunPane, .sessionReconnect,
             .sessionRestart, .sessionOverlaySubmit, .keymapRun, .sessionCloseChecked, .sessionProgress, .sessionClose, .sessionDuplicate, .sessionSelect, .sessionGo, .sessionRename, .sessionReveal,
             .sessionMove, .sessionType,
             .sessionStatus, .sessionRestore, .sessionFlag, .sessionContext, .sessionInfo, .sessionSeen,
             .sessionSplit, .sessionSplitClose, .sessionSplitClosePane, .sessionSwap, .sessionLead, .sessionScratch, .sessionFocus,
             .sessionCopy, .sessionPaste, .sessionPasteText, .sessionSelectAll, .sessionSearch,
             .sessionOverlayOpen, .sessionOverlayClose, .sessionOverlayResize, .sessionOverlayResult,
             .sessionOverlayReload, .sessionOverlayNavigate,
             .sessionOverlayCopy, .sessionOverlayText, .sessionOverlaySearch, .sessionOverlayChanges, .sessionOverlayFollow,
             .sessionOverlayWrap, .sessionOverlayExpand, .sessionOverlayFiles, .zmxKillPane, .sessionDetach, .sessionReattach,
             .sessionHudOpen, .sessionHudUpdate, .sessionHudClose,
             .askOpen, .askAgent,
             .sessionBackground, .sessionResize, .sessionText, .notify,
             .fontInc, .fontDec, .fontReset:
            return routeOwningSession(req.target) ?? .controller(gController)
        case .workspaceDetach, .workspaceReattach, .workspaceTint, .workspaceFlag, .workspaceRename, .workspaceDelete, .workspaceSelect, .workspaceMove, .workspaceFocus,
             .workspaceCollapse, .workspaceExpand:
            return routeOwningWorkspace(req.target) ?? .controller(gController)
        case .sessionNew:
            return routeOwningWorkspace(req.args?.workspace) ?? .controller(gController)
        case .surfaceCursor where req.args?.paneID?.isEmpty == false:
            let target = req.target?.trimmingCharacters(in: .whitespacesAndNewlines)
            if target == "quick" || target.flatMap(TerminalSurfaceID.init(rawValue:)) != nil {
                return .failure("surface.cursor: --pane-id takes a session target")
            }
            return routeOwningSession(req.target) ?? .controller(gController)
        case .surfaceZoom, .surfaceCursor:
            return routeOwningSurface(req.target) ?? .controller(gController)
        case .catalogSubscribe, .catalogOp, .windowRemoteOpen, .windowRemoteDismiss, .updateCheck, .tree, .eventsRead, .workspaceNew, .workspaceGo, .quick, .quickType, .quickText, .dashboard,
             .sidebarPanelOpen, .sidebarPanelClose, .sidebarPanelReload, .sidebarPanelCollapse, .sidebarPanelExpand, .sidebarPanelHeight, .sidebarPanelAttach,
             .sidebarProjectionSet, .sidebarProjectionShow, .sidebarProjectionDelete, .windowRemoteReconnect,
             .sidebar, .sidebarMode, .sidebarDensity, .sidebarWorkspaceWeight, .sidebarFlaggedLayout, .sidebarExpand, .sidebarCollapse, .workspaceFilter,
             .windowNew, .windowList, .windowSelect, .windowGo, .windowClose, .windowRename, .windowDelete,
             .windowResize, .windowMove, .windowZoom, .windowFullscreen, .windowMinimize,
             .keymapReload, .keymapList, .hooksReload, .hooksList, .configReload, .themeSet, .themeList,
             .pickOpen, .pickResult, .pickCancel, .askResult, .askCancel, .sidebarWidth,
             .restoreClear, .restoreCapture, .restoreMode, .recentClear, .version,
             .remoteList, .questionAnswer, .questionPresence, .browserLinks, .recentList, .recentOpen, .sessionOverlayPageServe,
             .browserClear, .zmxScreen, .zmxList, .zmxPrune, .zmxKill, .zmxReset, .zmxTree, .zmxAttach, .zmxPresent,
             .sessionOverlayJobRun, .msgSend, .msgRead, .msgAck, .zmxAttachGroup, .debugAppearance,
             .actionRun, .insert, .insertSubmit,
             .reviewOpen, .reviewShow, .reviewNote, .reviewAnswer, .reviewSubmit, .reviewCancel, .reviewResult, .reviewMove, .reviewLater:
            return .controller(gController)
        }
    }

    @MainActor private static func explicitTarget(_ target: String?) -> String? {
        guard let target = target?.trimmingCharacters(in: .whitespacesAndNewlines),
              !target.isEmpty, target != "active" else { return nil }
        return target
    }

    @MainActor private static func routeOwningSession(_ target: String?) -> ControllerRoute? {
        guard let target = explicitTarget(target) else { return nil }
        let controllers = gWindows.values
        let candidates = controllers.flatMap { $0.store.workspaces.flatMap { $0.sessions.map(\.id) } }
        switch ControlResolve.resolve(target, candidates: candidates, active: nil) {
        case .resolved(let id):
            return .controller(controllers.first { $0.store.session(withID: id) != nil })
        case .ambiguous(let hits):
            return .failure(ControlResolve.ambiguousMessage(noun: "session", target: target, hits: hits))
        case .notFound:
            return .failure(ControlResolve.notFoundMessage(noun: "session", target: target))
        }
    }

    @MainActor private static func routeOwningSurface(_ target: String?) -> ControllerRoute? {
        guard let target = explicitTarget(target), target != "quick",
              let surfaceID = TerminalSurfaceID(rawValue: target) else { return nil }
        return routeOwningSession(surfaceID.sessionID.uuidString)
    }

    @MainActor private static func routeOwningWorkspace(_ target: String?) -> ControllerRoute? {
        guard let target = explicitTarget(target) else { return nil }
        if target == ControlWorkspaceNode.rootTarget { return nil }
        let controllers = gWindows.values
        let candidates = controllers.flatMap { $0.store.workspaces.map(\.id) }
        switch ControlResolve.resolve(target, candidates: candidates, active: nil) {
        case .resolved(let id):
            return .controller(controllers.first { $0.store.workspaces.contains { $0.id == id } })
        case .ambiguous(let hits):
            return .failure(ControlResolve.ambiguousMessage(noun: "workspace", target: target, hits: hits))
        case .notFound:
            return .failure(ControlResolve.notFoundMessage(noun: "workspace", target: target))
        }
    }

    private func readLine(_ conn: Int32) -> Data? {
        var buffer = Data()
        var byte: UInt8 = 0
        while true {
            var pfd = pollfd(fd: conn, events: Int16(POLLIN), revents: 0)
            let ready = poll(&pfd, 1, Self.readTimeoutMS)
            if ready == 0 { return nil }
            if ready < 0 {
                if errno == EINTR { continue }
                return nil
            }
            guard (pfd.revents & Int16(POLLIN)) != 0 else { return nil }
            let n = read(conn, &byte, 1)
            if n == 0 { return buffer.isEmpty ? nil : buffer }
            if n < 0 { return nil }
            if byte == 0x0A { return buffer }
            buffer.append(byte)
            if buffer.count > Self.maxLine { return nil }
        }
    }

    private func writeAll(_ conn: Int32, _ data: Data) -> Bool {
        data.withUnsafeBytes { raw in
            guard let base = raw.bindMemory(to: UInt8.self).baseAddress else { return true }
            var offset = 0
            while offset < data.count {
                let n = Glibc.send(conn, base + offset, data.count - offset, Int32(MSG_NOSIGNAL))
                if n < 0, errno == EINTR { continue }
                if n <= 0 { return false }
                offset += n
            }
            return true
        }
    }
}

private final class ResponseBox: @unchecked Sendable {
    var value = ControlResponse(ok: false, error: "internal")
}
