import Foundation
import Testing
import agtermCore
@testable import LinuxIntegrations

@Suite("Copilot CLI and Antigravity CLI hooks")
struct IntegrationAgentHooksTests {
    @Test("absent agent homes are unavailable and never created")
    func absentHomes() throws {
        let fixture = try Fixture()
        try fixture.makeHookResources()
        let service = fixture.service(path: [])
        #expect(service.status()[.copilotHooks]?.state == .unavailable)
        #expect(service.status()[.agyHooks]?.state == .unavailable)
        #expect(try service.apply(service.planHooks()).succeeded)
        #expect(!FileManager.default.fileExists(atPath: fixture.home.appendingPathComponent(".copilot").path))
        #expect(!FileManager.default.fileExists(atPath: fixture.home.appendingPathComponent(".gemini").path))
    }

    @Test("hooks install beside the user's own agy hooks, backed up, and idempotent")
    func installs() throws {
        let fixture = try Fixture()
        try fixture.makeHookResources()
        try FileManager.default.createDirectory(at: fixture.home.appendingPathComponent(".copilot"),
                                                withIntermediateDirectories: true)
        let agy = fixture.home.appendingPathComponent(".gemini/config/hooks.json")
        try fixture.write(#"{"mine":{"Stop":[{"type":"command","command":"echo done"}]}}"#, to: agy)
        let service = fixture.service(path: [])
        #expect(service.status()[.copilotHooks]?.state == .notInstalled)
        #expect(service.status()[.agyHooks]?.state == .notInstalled)

        #expect(try service.apply(service.planHooks()).succeeded)
        #expect(service.status()[.copilotHooks]?.state == .installed)
        #expect(service.status()[.agyHooks]?.state == .installed)
        let merged = try String(contentsOf: agy, encoding: .utf8)
        #expect(merged.contains("echo done") && merged.contains(AgentHooksInstall.Agy.wrapperName))
        #expect(FileManager.default.fileExists(atPath: agy.path + ".bak"))
        let copilot = fixture.home.appendingPathComponent(".copilot/hooks/\(AgentHooksInstall.Copilot.fileName)")
        #expect(try String(contentsOf: copilot, encoding: .utf8).contains(AgentHooksInstall.Copilot.wrapperName))
        #expect(try service.planHooks().canApply == false)
    }

    @Test("files holding foreign or invalid hooks are conflicts and stay untouched")
    func conflicts() throws {
        let fixture = try Fixture()
        try fixture.makeHookResources()
        let copilot = fixture.home.appendingPathComponent(".copilot/hooks/\(AgentHooksInstall.Copilot.fileName)")
        let foreign = #"{"version":1,"hooks":{"agentStop":[{"type":"command","bash":"notify-send done"}]}}"#
        try fixture.write(foreign, to: copilot)
        let agy = fixture.home.appendingPathComponent(".gemini/config/hooks.json")
        try fixture.write("{not json", to: agy)
        let service = fixture.service(path: [])
        #expect(service.status()[.copilotHooks]?.state == .conflict)
        #expect(service.status()[.agyHooks]?.state == .conflict)
        let plan = try service.planHooks()
        #expect(plan.conflicts.contains { $0.contains(copilot.path) })
        #expect(plan.conflicts.contains { $0.contains(agy.path) })
        _ = try? service.apply(plan)
        #expect(try String(contentsOf: copilot, encoding: .utf8) == foreign)
        #expect(try String(contentsOf: agy, encoding: .utf8) == "{not json")
    }

    @Test("a cookbook Copilot hooks file is reported, since it would post statuses twice")
    func cookbookWarning() throws {
        let fixture = try Fixture()
        try fixture.makeHookResources()
        try fixture.write("{\"bash\": \"$HOME/.config/agterm/agent-status/\(AgentHooksInstall.wrapperName) active\"}",
                          to: fixture.home.appendingPathComponent(".copilot/hooks/\(AgentHooksInstall.Copilot.cookbookFileName)"))
        let plan = try fixture.service(path: []).planHooks()
        #expect(plan.warnings.contains { $0.contains(AgentHooksInstall.Copilot.cookbookFileName) })
    }

    @Test("COPILOT_HOME moves the Copilot root")
    func copilotHome() {
        let environment = IntegrationEnvironment.process(environment: ["HOME": "/home/u", "COPILOT_HOME": "/opt/copilot"],
                                                         arguments: ["/usr/bin/agterm-linux"])
        #expect(environment.copilotDirectory.path == "/opt/copilot")
        let defaulted = IntegrationEnvironment.process(environment: ["HOME": "/home/u"], arguments: ["/usr/bin/agterm-linux"])
        #expect(defaulted.copilotDirectory.path == "/home/u/.copilot")
    }
}
