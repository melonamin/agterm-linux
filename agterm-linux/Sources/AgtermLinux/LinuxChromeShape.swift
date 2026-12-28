import Foundation
import agtermCore

/// Corner radii for the chrome, from one base radius: pane cards take it as is, floating surfaces (menus,
/// palettes) sit one step rounder, and row highlights nest inside at most 8px. Zero squares everything.
struct LinuxChromeShape: Equatable, Sendable {
    static let defaultRadius = 10

    let card: Int
    let popover: Int
    let row: Int

    init(radius: Int) {
        let base = max(0, min(radius, 24))
        card = base
        popover = base == 0 ? 0 : min(base + 2, 16)
        row = min(base, 8)
    }

    /// `hyprlandRounding` is read only for `.hyprland`; nil (not on Hyprland, or no answer) keeps the default.
    init(style: CornerStyle, hyprlandRounding: () -> Int?) {
        switch style {
        case .rounded: self.init(radius: Self.defaultRadius)
        case .square: self.init(radius: 0)
        case .hyprland: self.init(radius: hyprlandRounding() ?? Self.defaultRadius)
        }
    }
}

/// Reads Hyprland's `decoration:rounding` over its request socket, the query `hyprctl getoption` makes.
enum LinuxHyprland {
    static func rounding(environment: [String: String] = ProcessInfo.processInfo.environment) -> Int? {
        guard let signature = environment["HYPRLAND_INSTANCE_SIGNATURE"], !signature.isEmpty,
              let runtime = environment["XDG_RUNTIME_DIR"], !runtime.isEmpty,
              let reply = request("j/getoption decoration:rounding",
                                  socket: "\(runtime)/hypr/\(signature)/.socket.sock") else { return nil }
        return parseRounding(reply)
    }

    static func parseRounding(_ reply: String) -> Int? {
        guard let data = reply.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let value = object["int"] as? Int else { return nil }
        return value
    }

    /// One request/response exchange, bounded so a wedged compositor cannot stall the caller.
    private static func request(_ command: String, socket path: String) -> String? {
        let fd = Glibc.socket(AF_UNIX, Int32(SOCK_STREAM.rawValue), 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var timeout = timeval(tv_sec: 0, tv_usec: 200_000)
        for option in [SO_RCVTIMEO, SO_SNDTIMEO] {
            setsockopt(fd, SOL_SOCKET, option, &timeout, socklen_t(MemoryLayout<timeval>.size))
        }
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = path.utf8CString
        guard bytes.count <= MemoryLayout.size(ofValue: address.sun_path) else { return nil }
        withUnsafeMutablePointer(to: &address.sun_path) { destination in
            destination.withMemoryRebound(to: CChar.self, capacity: bytes.count) { buffer in
                bytes.withUnsafeBufferPointer { buffer.update(from: $0.baseAddress!, count: $0.count) }
            }
        }
        let connected = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else { return nil }
        let message = Array(command.utf8)
        guard message.withUnsafeBytes({ send(fd, $0.baseAddress, $0.count, 0) }) == message.count else { return nil }
        var reply: [UInt8] = []
        var chunk = [UInt8](repeating: 0, count: 4096)
        while reply.count < 65_536 {
            let count = chunk.withUnsafeMutableBytes { recv(fd, $0.baseAddress, $0.count, 0) }
            guard count > 0 else { break }
            reply.append(contentsOf: chunk[..<count])
        }
        return reply.isEmpty ? nil : String(decoding: reply, as: UTF8.self)
    }
}
