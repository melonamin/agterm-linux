import Foundation
import Testing
@testable import LinuxIntegrations

struct ClaudeInterruptTests {
    @Test(arguments: ["2.1.100", "2.1.101", "2.1.335", "unknown"])
    func installAndStatus(version: String) throws {
        let fixture = try Fixture()
        try fixture.makeHookResources()
        try fixture.write("#!/bin/sh\necho '\(version) (Claude Code)'\n",
                          to: fixture.bin.appendingPathComponent("claude"), mode: 0o755)
        let service = IntegrationService(environment: fixture.service(path: [fixture.bin]).environment, skipOpenCode: true)
        let settings = fixture.home.appendingPathComponent(".claude/settings.json")
        try fixture.write("{}", to: settings)
        #expect(try service.apply(service.planHooks()).succeeded)
        let installed = try String(contentsOf: settings, encoding: .utf8)
        #expect(installed.contains("\"Interrupt\"") == ["2.1.101", "2.1.335"].contains(version))
        #expect(service.status()[.claudeHooks]?.state == .installed)
        #expect(!(try service.planHooks()).steps.contains { $0.path == settings.path })
    }
}
