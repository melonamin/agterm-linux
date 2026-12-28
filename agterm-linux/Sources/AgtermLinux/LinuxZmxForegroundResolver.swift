import Foundation
import agtermCore

/// Resolves a zmx daemon leader to its pty's foreground process group through `/proc/<pid>/stat`.
/// A capture or `tree` pass takes one kernel leader scan that serves every pane of that pass.
@MainActor
final class LinuxZmxForegroundResolver {
    typealias Probe = @Sendable (Int32) -> Int32?

    struct Snapshot: Sendable {
        let leaders: [String: Int32]
        let probe: Probe
        var daemonForeground: (@Sendable (String) -> Int32?)?

        func foregroundPID(sessionName: String) -> Int32? {
            if let daemonForeground { return daemonForeground(sessionName) }
            return leaders[sessionName].flatMap(probe)
        }
    }

    private let client: LinuxZmxClient
    private let probe: Probe
    private let leaders: @MainActor () -> [String: Int32]?

    init(client: LinuxZmxClient, probe: @escaping Probe = LinuxZmxForegroundResolver.terminalForegroundGroup(_:),
         leaders: (@MainActor () -> [String: Int32]?)? = nil) {
        self.client = client
        self.probe = probe
        self.leaders = leaders ?? { client.sessionLeaderPIDs() }
    }

    /// Nil when the scan failed, which leaves every wrapped pane of the pass unknown.
    func freshSnapshot(timeout _: TimeInterval?) -> Snapshot? {
        leaders().map { Snapshot(leaders: $0, probe: probe) }
    }

    /// Exit capture must not wait on a listing that serially asks every daemon, including unrelated stalled ones.
    func captureSnapshot() -> Snapshot {
        let daemons = LinuxZmxDaemonForeground.snapshot(directory: client.socketDirectory)
        return Snapshot(leaders: [:], probe: probe, daemonForeground: {
            daemons.foreground(name: $0)
        })
    }

    func passSnapshot(for sessions: [Session], timeout: TimeInterval?) -> Snapshot? {
        ZmxForegroundRefreshPolicy.hasWrappedPane(in: sessions.filter(\.isPersistable))
            ? freshSnapshot(timeout: timeout) : nil
    }

    /// A wrapped pane's local pty foreground is its zmx attach client, so a failed daemon lookup reports
    /// unknown rather than falling back to it.
    nonisolated static func paneForegroundPID(backedByZmx: Bool, paneIdentity: UUID?, snapshot: Snapshot?,
                                              localForeground: () -> Int32?) -> Int32? {
        guard backedByZmx else { return localForeground().flatMap { $0 > 0 ? $0 : nil } }
        guard let paneIdentity else { return nil }
        return snapshot?.foregroundPID(sessionName: ZmxSupport.daemonName(for: paneIdentity))
    }

    /// Linux proc stat fields after the parenthesized command begin with state, ppid, pgrp, session,
    /// tty_nr, tpgid. Split after the LAST `)` because a process name may itself contain parentheses.
    nonisolated static func terminalForegroundGroup(_ pid: Int32) -> Int32? {
        guard let text = try? String(contentsOfFile: "/proc/\(pid)/stat", encoding: .utf8) else { return nil }
        return terminalForegroundGroup(stat: text)
    }

    nonisolated static func terminalForegroundGroup(stat text: String) -> Int32? {
        guard let close = text.lastIndex(of: ")") else { return nil }
        let fields = text[text.index(after: close)...].split(whereSeparator: \.isWhitespace)
        guard fields.count > 5, let tpgid = Int32(fields[5]), tpgid > 0 else { return nil }
        return tpgid
    }
}

@MainActor var gZmxForegroundResolver: LinuxZmxForegroundResolver?
