import Testing
import agtermCore
@testable import AgtermLinux

@Suite("Resolved Ghostty chrome colors")
struct GhosttyConfigThemeTests {
    @Test("resolved config channels drive the chrome palette")
    func resolvedChannels() {
        let values: [String: GhosttyConfigTheme.RGB] = [
            "background": .init(red: 255, green: 252, blue: 240),
            "foreground": .init(red: 16, green: 15, blue: 15),
            "selection-background": .init(red: 206, green: 205, blue: 195),
            "selection-foreground": .init(red: 32, green: 94, blue: 166),
        ]

        #expect(
            GhosttyConfigTheme.colors(read: { values[$0] })
                == ThemeColors(
                    background: "#FFFCF0",
                    foreground: "#100F0F",
                    selectionBackground: "#CECDC3",
                    selectionForeground: "#205EA6"))
    }

    @Test("theme file lines resolve the last assignment per key, skipping comments")
    func themeFileLines() {
        let lines = [
            "# background = #000000",
            "  background = #111111  ",
            "foreground=#222222",
            "background = #333333",
            "palette = 1=#ff0000",
            "selection-background = #444444",
        ]
        #expect(
            ThemeColorResolver.colors(fromLines: lines)
                == ThemeColors(
                    background: "#333333", foreground: "#222222",
                    selectionBackground: "#444444", selectionForeground: nil))
    }

    @Test("a missing theme file falls back to the supplied lines")
    func missingThemeFallsBack() {
        let colors = ThemeColorResolver.colors(
            forTheme: "no-such-theme", themesDir: "/nonexistent", fallbackLines: AppSettings.agtermThemeLines)
        #expect(colors.background == "#303030")
        #expect(colors.foreground == "#ffffff")
    }

    @Test("theme file lines read the palette blue as the accent")
    func paletteAccent() {
        let lines = ["palette = 4=#89b4fa", "palette = 1 = #f38ba8", "# palette = 4=#000000"]
        #expect(ThemeColorResolver.colors(fromLines: lines).accent == "#89b4fa")
        #expect(ThemeColorResolver.paletteEntry(1, in: lines) == "#f38ba8")
        #expect(ThemeColorResolver.paletteEntry(2, in: lines) == nil)
    }

    @Test("window theme CSS re-themes libadwaita through both named colors and CSS variables")
    func windowThemeCSS() {
        let palette = LinuxChromePalette(background: "#1E1E2E", foreground: "#CDD6F4", accent: "#89B4FA")
        let css = ThemeColorResolver.windowThemeCSS(palette)
        #expect(css.contains("@define-color window_bg_color \(palette.chrome);"))
        #expect(css.contains("@define-color view_bg_color #1E1E2E;"))
        #expect(css.contains("@define-color popover_bg_color \(palette.popover);"))
        #expect(css.contains("--window-bg-color: \(palette.chrome);"))
        // Stock accent fills carry `accent_fg_color` text, which is only readable on the deepened fill.
        #expect(css.contains("--accent-bg-color: \(palette.accentFill);"))
        #expect(css.contains("@define-color destructive_color \(palette.destructive);"))
        #expect(css.contains("--accent-color: \(palette.accent);"))
        // A translucent window must let Ghostty's alpha through the pane host and its corner mask.
        #expect(css.contains("window.agterm-translucent .agterm-pane { background-color: transparent; }"))
        #expect(css.contains("window.agterm-translucent .agterm-pane-frame { box-shadow: none; }"))
        #expect(!ThemeColorResolver.windowThemeCSS(palette, cssVariables: false).contains(":root"))
        #expect(css.contains(".agterm-sidebar row.agterm-selected {\n    background-color: \(palette.selected);"))
        #expect(css.contains("border: 1px solid \(palette.border); border-radius: 10px;"))
        #expect(ThemeColorResolver.windowThemeCSS(palette, paneEdge: "#123456")
            .contains("border: 1px solid #123456; border-radius: 10px;"))
        // Without a compositor GTK marks the window solid-csd and a shadow would paint as an opaque box.
        #expect(css.contains(".solid-csd popover > contents { border-radius: 0; box-shadow: none; }"))
    }

    @Test("menu labels override the row-parented sidebar label color")
    func menuLabelsOutrankSidebarLabels() {
        let palette = LinuxChromePalette(background: "#1E1E2E", foreground: "#CDD6F4", accent: "#89B4FA")
        let css = ThemeColorResolver.windowThemeCSS(palette)
        #expect(css.contains("popover.menu modelbutton, popover.menu modelbutton label { color: \(palette.text); }"))
        #expect(css.contains("popover.menu modelbutton:selected label, popover.menu modelbutton:hover arrow,"))
    }
}

@Suite("Chrome palette derivation")
struct LinuxChromePaletteTests {
    private static let themes: [(bg: String, fg: String, accent: String?)] = [
        ("#1E1E2E", "#CDD6F4", "#89B4FA"),   // Catppuccin Mocha
        ("#EFF1F5", "#4C4F69", "#1E66F5"),   // Catppuccin Latte
        ("#000000", "#FFFFFF", "#0000FF"),   // unreadable blue on black
        ("#FDF6E3", "#657B83", "#268BD2"),   // Solarized Light
        ("#303030", "#FFFFFF", nil),         // agterm default, no palette
    ]

    @Test("text tones hold their contrast floors on every surface they appear on", arguments: themes.indices)
    func textFloors(index: Int) {
        let theme = Self.themes[index]
        let p = LinuxChromePalette(background: theme.bg, foreground: theme.fg, accent: theme.accent)
        // A floor above the theme's own foreground contrast is unreachable; the tone then stays at it.
        for surface in [p.card, p.chrome, p.popover] {
            let reachable = LinuxChromePalette.contrast(p.text, surface)
            #expect(LinuxChromePalette.contrast(p.textSecondary, surface) >= min(4.5, reachable) - 0.3)
            #expect(LinuxChromePalette.contrast(p.textTertiary, surface) >= min(2.6, reachable) - 0.3)
        }
        #expect(LinuxChromePalette.contrast(p.onAccent, p.accentFill) >= 3)
        #expect(LinuxChromePalette.contrast(p.accent, p.card) >= 3)
        for surface in [p.card, p.chrome, p.popover] {
            #expect(LinuxChromePalette.contrast(p.destructive, surface) >= min(4.5, LinuxChromePalette.contrast(p.text, surface)) - 0.3)
        }
        #expect(LinuxChromePalette.contrast("#FFFFFF", p.destructiveFill) >= 4.5)
    }

    @Test("dark themes put the chrome below the terminal and float menus above it")
    func darkHierarchy() {
        let p = LinuxChromePalette(background: "#1E1E2E", foreground: "#CDD6F4", accent: "#89B4FA")
        #expect(p.isDark)
        #expect(LinuxChromePalette.luminance(p.chrome) < LinuxChromePalette.luminance(p.card))
        #expect(LinuxChromePalette.luminance(p.popover) > LinuxChromePalette.luminance(p.card))
        #expect(p.accent == "#89B4FA")
        #expect(p.accentFill != p.accent)   // pastel blue deepened under white text
        #expect(p.onAccent == "#FFFFFF")
    }

    @Test("the Sidebar Tint wash shifts the whole chrome")
    func chromeShift() {
        let neutral = LinuxChromePalette(background: "#1E1E2E", foreground: "#CDD6F4", accent: nil)
        let lighter = LinuxChromePalette(background: "#1E1E2E", foreground: "#CDD6F4", accent: nil,
                                         chromeShift: AppSettings.sidebarShiftAmount(strength: 0))
        #expect(LinuxChromePalette.luminance(lighter.chrome) > LinuxChromePalette.luminance(neutral.chrome))
    }

    @Test("an unreadable theme blue falls back to a fixed one")
    func accentFallback() {
        #expect(LinuxChromePalette(background: "#000000", foreground: "#FFFFFF", accent: "#0000FF").accent == "#5294E2")
        #expect(LinuxChromePalette(background: "#FFFFFF", foreground: "#000000", accent: "#FFFF00").accent == "#1C71D8")
    }

    @Test("color math")
    func colorMath() {
        #expect(LinuxChromePalette.mix("#000000", "#FFFFFF", 0.5) == "#808080")
        #expect(LinuxChromePalette.normalized("#abcdef") == "#ABCDEF")
        #expect(LinuxChromePalette.normalized("abcdef") == nil)
        #expect(abs(LinuxChromePalette.contrast("#000000", "#FFFFFF") - 21) < 0.01)
    }
}

/// The theme-picker preview override: the builder both the preview and the commit path share, and the
/// precedence every preview-path settings reader resolves through. Serialized because
/// `AppController.themePreviewSettings` is a process-global static.
@MainActor
@Suite(.serialized)
struct AppControllerThemeSettingsTests {
    @Test("a theme name pins one appearance-independent theme and keeps the rest of the settings")
    func themeSettingsPinsTheName() {
        var base = AppSettings()
        base.theme = "old"
        base.darkTheme = "old-dark"
        base.followSystemAppearance = true
        base.sidebarFontSize = 13
        let settings = AppController.themeSettings("Nord", base: base)
        #expect(settings.theme == "Nord")
        #expect(settings.darkTheme == nil)          // one value, so a system appearance flip cannot undo it
        #expect(settings.followSystemAppearance == nil)
        #expect(settings.sidebarFontSize == 13)     // unrelated settings survive the theme change
    }

    @Test("an empty or absent name clears back to ghostty's built-in default")
    func themeSettingsClearsForEmptyNames() {
        var base = AppSettings()
        base.theme = "old"
        #expect(AppController.themeSettings(nil, base: base).theme == nil)
        #expect(AppController.themeSettings("", base: base).theme == nil)
    }

    @Test("preview-path readers see the live preview, and the persisted theme once it is cleared")
    func resolvedThemeSettingsPrefersTheLivePreview() {
        AppController.themePreviewSettings = nil
        defer { AppController.themePreviewSettings = nil }
        var persisted = AppSettings()
        persisted.theme = "persisted"

        #expect(AppController.resolvedThemeSettings(persisted: persisted).theme == "persisted")

        var preview = AppSettings()
        preview.theme = "preview"
        AppController.themePreviewSettings = preview
        // this is the reported bug: while a preview is up, a config_change re-resolve must NOT fall back to
        // the persisted theme and repaint the chrome with it
        #expect(AppController.resolvedThemeSettings(persisted: persisted).theme == "preview")

        AppController.themePreviewSettings = nil    // what every picker exit path must do
        #expect(AppController.resolvedThemeSettings(persisted: persisted).theme == "persisted")
    }
}
