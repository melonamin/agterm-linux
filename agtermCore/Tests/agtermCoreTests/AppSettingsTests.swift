import Foundation
import Testing
@testable import agtermCore

struct AppSettingsTests {
    @Test func cornerStyleDefaultsToRoundedResolvesTolerantlyAndIsNotAGhosttyKey() throws {
        #expect(AppSettings().effectiveCornerStyle == .rounded)
        #expect(AppSettings(cornerStyle: "hyprland").effectiveCornerStyle == .hyprland)
        #expect(AppSettings(cornerStyle: "bogus").effectiveCornerStyle == .rounded)
        #expect(AppSettings(cornerStyle: "square").ghosttyConfigLines() == AppSettings().ghosttyConfigLines())
        let decoded = try JSONDecoder().decode(AppSettings.self, from: Data(#"{"cornerStyle":"square"}"#.utf8))
        #expect(decoded.effectiveCornerStyle == .square)
    }

    @Test func unknownInterfaceElementDecodesTolerantly() throws {
        // forward-compat rule: an unknown name is dropped from the resolved set and must not fail the
        // whole decode.
        let decoded = try JSONDecoder().decode(
            AppSettings.self,
            from: Data(#"{ "hiddenInterfaceElements": ["scratch", "teleporter"], "fontSize": 16 }"#.utf8))
        #expect(decoded.fontSize == 16)
        #expect(decoded.resolvedHiddenInterfaceElements == [.backForward, .workspaceName, .scratch, .overlayToggle, .customCommands])
        #expect(decoded.isInterfaceElementHidden(.scratch))
    }
}
