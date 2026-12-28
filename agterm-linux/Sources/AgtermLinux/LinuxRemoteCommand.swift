import Foundation
import agtermCore
#if canImport(Glibc)
import Glibc
#endif

/// Only an argument-parser refusal means the peer predates file negotiation.
struct LinuxPageAttach: Sendable {
    let current: [String]
    let legacy: [String]

    init(host: String, target: String) throws {
        let arguments = ["session", "overlay", "page-attach", "--target", target]
        current = try RemoteSession.controlCommand(host: host, arguments: arguments + ["--accept-files"])
        legacy = try RemoteSession.controlCommand(host: host, arguments: arguments)
    }

    func run(using execute: ([String]) -> RemoteCommandResult = { LinuxRemoteCommand.run($0, deadline: 30) }) -> RemoteCommandResult {
        let result = execute(current)
        return result.refusedArguments ? execute(legacy) : result
    }

    func restore(completion: @escaping @MainActor (RemoteCommandResult) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let result = run { LinuxRemoteCommand.run($0, deadline: 8) }
            runOnMain { MainActor.assumeIsolated { completion(result) } }
        }
    }
}

enum LinuxRemoteCommand {
    static let treeDeadline: TimeInterval = 8
    private static let terminationGrace: TimeInterval = 0.25

    static func run(_ argv: [String], deadline: TimeInterval,
                    input: Data? = nil, inputURL: URL? = nil) -> RemoteCommandResult {
        guard !argv.isEmpty else {
            return RemoteCommandResult(status: 127, stdout: "", stderr: "no command to run")
        }
        let output = TemporaryOutput()
        let errors = TemporaryOutput()
        let inputFile = input.flatMap(TemporaryInput.init)
        let inputHandle = inputURL.flatMap { try? FileHandle(forReadingFrom: $0) }
        defer { try? inputHandle?.close() }
        if inputURL != nil, inputHandle == nil {
            return RemoteCommandResult(status: 1, stdout: "", stderr: "could not open command input file")
        }
        guard let output, let errors else {
            return RemoteCommandResult(status: 1, stdout: "", stderr: "could not create command output files")
        }
        if input != nil, inputFile == nil {
            return RemoteCommandResult(status: 1, stdout: "", stderr: "could not create command input file")
        }

        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = argv
        process.environment = gdkEnvironment.restoringChildEnvironment(ProcessInfo.processInfo.environment)
        process.standardOutput = output.handle
        process.standardError = errors.handle
        process.standardInput = inputHandle ?? inputFile?.handle ?? FileHandle.nullDevice
        let finished = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in finished.signal() }
        do {
            try process.run()
        } catch {
            return RemoteCommandResult(status: 1, stdout: "", stderr: String(describing: error))
        }
        // Foundation's Process retains itself through its run-loop source until waitUntilExit() drops it.
        defer { process.waitUntilExit() }
        if finished.wait(timeout: .now() + deadline) == .timedOut {
            process.terminate()
            if finished.wait(timeout: .now() + terminationGrace) == .timedOut {
                _ = Glibc.kill(process.processIdentifier, SIGKILL)
                process.waitUntilExit()
            }
            output.closeForReading()
            errors.closeForReading()
            return RemoteCommandResult(status: 124, stdout: output.read(), stderr: "remote command timed out")
        }
        output.closeForReading()
        errors.closeForReading()
        return RemoteCommandResult(status: process.terminationStatus,
                                   stdout: output.read(), stderr: errors.read())
    }

}

private final class TemporaryInput {
    let path: String
    let handle: FileHandle

    init?(data: Data) {
        var template = Array((NSTemporaryDirectory() + "/agterm-input-XXXXXX").utf8CString)
        let descriptor = mkstemp(&template)
        guard descriptor >= 0 else { return nil }
        path = String(decoding: template.dropLast().map { UInt8(bitPattern: $0) }, as: UTF8.self)
        guard data.withUnsafeBytes({ raw in
            guard let base = raw.baseAddress else { return true }
            var offset = 0
            while offset < data.count {
                let count = Glibc.write(descriptor, base + offset, data.count - offset)
                if count < 0, errno == EINTR { continue }
                guard count > 0 else { return false }
                offset += count
            }
            return true
        }) else {
            Glibc.close(descriptor)
            unlink(path)
            return nil
        }
        _ = lseek(descriptor, 0, SEEK_SET)
        handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
    }

    deinit {
        try? handle.close()
        try? FileManager.default.removeItem(atPath: path)
    }
}

private final class TemporaryOutput {
    let path: String
    let handle: FileHandle

    init?() {
        var template = Array((NSTemporaryDirectory() + "/agterm-remote-XXXXXX").utf8CString)
        let descriptor = mkstemp(&template)
        guard descriptor >= 0 else { return nil }
        path = String(decoding: template.dropLast().map { UInt8(bitPattern: $0) }, as: UTF8.self)
        handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
    }

    deinit {
        try? handle.close()
        try? FileManager.default.removeItem(atPath: path)
    }

    func closeForReading() {
        try? handle.synchronize()
        try? handle.close()
    }

    func read() -> String {
        // Data(contentsOf:) leaks 4 KiB per empty file until the toolchain carries swift-foundation#2311.
        var info = stat()
        guard lstat(path, &info) == 0, info.st_size > 0,
              let data = try? Data(contentsOf: URL(fileURLWithPath: path)) else { return "" }
        return String(decoding: data, as: UTF8.self)
    }
}
