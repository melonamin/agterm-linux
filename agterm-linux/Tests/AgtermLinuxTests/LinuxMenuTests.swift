import Testing
import agtermCore
@testable import AgtermLinux

@Suite("Context menus")
struct LinuxMenuTests {
    @Test("chords become GTK accelerator strings for the shortcut column")
    func accelerators() {
        #expect(LinuxMenuAccelerator.string(Chord(mods: [.control, .shift], key: "d")) == "<Control><Shift>d")
        #expect(LinuxMenuAccelerator.string(Chord(mods: [.control, .shift], key: "return")) == "<Control><Shift>Return")
        #expect(LinuxMenuAccelerator.string(Chord(mods: [.control], key: "`")) == "<Control>grave")
        #expect(LinuxMenuAccelerator.string(Chord(mods: [.command, .option], key: "left")) == "<Super><Alt>Left")
        #expect(LinuxMenuAccelerator.string(Chord(mods: [], key: "f5")) == "F5")
        #expect(LinuxMenuAccelerator.string(Chord(mods: [.control], key: "nosuchkey")) == nil)
    }

    @Test("a right-click opens the terminal menu only when it would otherwise do nothing")
    func terminalMenuRule() {
        #expect(AppController.terminalMenuOpens(rightClickPaste: false, mouseCaptured: false, role: .main))
        #expect(AppController.terminalMenuOpens(rightClickPaste: false, mouseCaptured: false, role: .split))
        #expect(AppController.terminalMenuOpens(rightClickPaste: false, mouseCaptured: false, role: .scratch))
        #expect(!AppController.terminalMenuOpens(rightClickPaste: true, mouseCaptured: false, role: .main))
        #expect(!AppController.terminalMenuOpens(rightClickPaste: false, mouseCaptured: true, role: .main))
        #expect(!AppController.terminalMenuOpens(rightClickPaste: false, mouseCaptured: false, role: .overlay))
        #expect(!AppController.terminalMenuOpens(rightClickPaste: false, mouseCaptured: false, role: .quick))
    }

    @Test("shared macOS font sizes land on the GTK body size")
    func fontScale() {
        #expect(LinuxFontScale.cssPoints(AppSettings.defaultSidebarFontSize) == 11)
        #expect(LinuxFontScale.cssPoints(20) == 16.9)
    }
}

@Suite("Chrome corner shape")
struct LinuxChromeShapeTests {
    @Test("one radius drives cards, floating surfaces and nested rows")
    func derivation() {
        let rounded = LinuxChromeShape(radius: 10)
        #expect((rounded.card, rounded.popover, rounded.row) == (10, 12, 8))
        let square = LinuxChromeShape(radius: 0)
        #expect((square.card, square.popover, square.row) == (0, 0, 0))
        let small = LinuxChromeShape(radius: 4)
        #expect((small.card, small.popover, small.row) == (4, 6, 4))
        #expect(LinuxChromeShape(radius: 99).card == 24)
    }

    @Test("Match Hyprland reads the compositor only for that style, and falls back to the default")
    func styles() {
        var asked = false
        let read: () -> Int? = { asked = true; return 3 }
        #expect(LinuxChromeShape(style: .square, hyprlandRounding: read).card == 0)
        #expect(LinuxChromeShape(style: .rounded, hyprlandRounding: read).card == LinuxChromeShape.defaultRadius)
        #expect(!asked)
        #expect(LinuxChromeShape(style: .hyprland, hyprlandRounding: read).card == 3)
        #expect(LinuxChromeShape(style: .hyprland, hyprlandRounding: { nil }).card == LinuxChromeShape.defaultRadius)
    }

    @Test("Hyprland's getoption reply yields its integer, and nothing off Hyprland")
    func hyprlandReply() {
        #expect(LinuxHyprland.parseRounding(#"{"option": "decoration:rounding", "int": 8, "set": true}"#) == 8)
        #expect(LinuxHyprland.parseRounding("no such option") == nil)
        #expect(LinuxHyprland.rounding(environment: [:]) == nil)
    }

    @Test("the theme stylesheet carries the shape's radii")
    func css() {
        let palette = LinuxChromePalette(background: "#1E1E2E", foreground: "#CDD6F4", accent: nil)
        let css = ThemeColorResolver.windowThemeCSS(palette, shape: LinuxChromeShape(radius: 4))
        #expect(css.contains("border-radius: 4px; box-shadow: 0 0 0 6px"))
        #expect(css.contains("popover > contents { border-radius: 6px;"))
        #expect(css.contains(".agterm-sidebar .navigation-sidebar > row { border-radius: 4px; }"))
    }
}
