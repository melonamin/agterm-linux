import CGtk
import Foundation
import agtermCore

extension AppSettings {
    static let agtermThemeLines = [
        "background = #303030",
        "foreground = #ffffff",
        "selection-background = #5b5b5b",
        "selection-foreground = #dfdfff",
    ]
}

struct ThemeColors: Equatable, Sendable {
    let background: String?
    let foreground: String?
    let selectionBackground: String?
    let selectionForeground: String?
    var splitDivider: String?
    /// The theme's palette blue (`palette = 4`), the chrome accent when it reads.
    var accent: String?
}

enum ThemeColorResolver {
    static func colors(fromLines lines: [String]) -> ThemeColors {
        func value(_ key: String) -> String? {
            var found: String?
            for raw in lines {
                let line = raw.trimmingCharacters(in: .whitespaces)
                if line.hasPrefix("#") { continue }
                guard let eq = line.firstIndex(of: "=") else { continue }
                if line[..<eq].trimmingCharacters(in: .whitespaces) == key {
                    found = String(line[line.index(after: eq)...]).trimmingCharacters(in: .whitespaces)
                }
            }
            return found
        }
        return ThemeColors(
            background: value("background"),
            foreground: value("foreground"),
            selectionBackground: value("selection-background"),
            selectionForeground: value("selection-foreground"),
            splitDivider: value("split-divider-color"),
            accent: paletteEntry(4, in: lines)
        )
    }

    static func paletteEntry(_ index: Int, in lines: [String]) -> String? {
        var found: String?
        for raw in lines {
            let line = raw.trimmingCharacters(in: .whitespaces)
            guard !line.hasPrefix("#"), let eq = line.firstIndex(of: "="),
                  line[..<eq].trimmingCharacters(in: .whitespaces) == "palette" else { continue }
            let entry = line[line.index(after: eq)...].trimmingCharacters(in: .whitespaces)
            let parts = entry.split(separator: "=", maxSplits: 1).map { $0.trimmingCharacters(in: .whitespaces) }
            if parts.count == 2, Int(parts[0]) == index { found = parts[1].hasPrefix("#") ? parts[1] : "#" + parts[1] }
        }
        return found
    }

    static func colors(forTheme theme: String?, themesDir: String?, fallbackLines: [String]) -> ThemeColors {
        if let theme, !theme.isEmpty, let dir = themesDir {
            let path = (dir as NSString).appendingPathComponent(theme)
            if let content = try? String(contentsOfFile: path, encoding: .utf8) {
                return colors(fromLines: content.components(separatedBy: "\n"))
            }
        }
        return colors(fromLines: fallbackLines)
    }

    static func shiftedHex(_ hex: String, amount: Double) -> String {
        guard amount != 0 else { return hex }
        let h = hex.trimmingCharacters(in: .whitespaces)
        guard h.hasPrefix("#") else { return hex }
        let digits = String(h.dropFirst())
        guard digits.count == 6, let value = Int(digits, radix: 16) else { return hex }
        let r = Double((value >> 16) & 0xFF) / 255
        let g = Double((value >> 8) & 0xFF) / 255
        let b = Double(value & 0xFF) / 255
        func shift(_ c: Double) -> Int {
            let v = amount >= 0 ? c * (1 - amount) : c + (1 - c) * (-amount)
            return max(0, min(255, Int((v * 255).rounded())))
        }
        return String(format: "#%02X%02X%02X", shift(r), shift(g), shift(b))
    }

    /// The chrome stylesheet for one theme. libadwaita is re-themed twice over: its legacy named colors
    /// (`@window_bg_color`, …) for GTK < 4.16 stylesheets and its CSS variables for current ones, so
    /// every stock widget lands on the same derived surfaces. The explicit rules then give the sidebar,
    /// panes and menus the shape the palette alone cannot. Loaded by `AppController.applyWindowThemeColors`
    /// into the display-wide provider (priority 650); pinned in `GhosttyConfigThemeTests`.
    /// `paneEdge` is the theme's `split-divider-color`: with panes drawn as cards, their edges are the divider.
    static func windowThemeCSS(_ p: LinuxChromePalette, shape: LinuxChromeShape = LinuxChromeShape(radius: LinuxChromeShape.defaultRadius),
                               paneEdge: String? = nil, cssVariables: Bool = true) -> String {
        let shade = p.isDark ? "alpha(#000000, 0.36)" : "alpha(#000000, 0.14)"
        let named: [(String, String)] = [
            ("window_bg_color", p.chrome), ("window_fg_color", p.text),
            ("view_bg_color", p.card), ("view_fg_color", p.text),
            ("headerbar_bg_color", p.chrome), ("headerbar_backdrop_color", p.chrome),
            ("headerbar_fg_color", p.text), ("headerbar_border_color", p.text),
            ("headerbar_shade_color", "transparent"),
            ("dialog_bg_color", p.popover), ("dialog_fg_color", p.text),
            ("card_bg_color", "alpha(\(p.text), 0.05)"), ("card_fg_color", p.text),
            ("card_shade_color", shade),
            ("popover_bg_color", p.popover), ("popover_fg_color", p.text), ("popover_shade_color", shade),
            ("shade_color", shade),
            ("sidebar_bg_color", p.chrome), ("sidebar_fg_color", p.text),
            ("sidebar_backdrop_color", p.chrome), ("sidebar_shade_color", "transparent"),
            ("sidebar_border_color", "transparent"),
            ("accent_bg_color", p.accentFill), ("accent_fg_color", p.onAccent), ("accent_color", p.accent),
            ("destructive_color", p.destructive), ("destructive_bg_color", p.destructiveFill),
            ("destructive_fg_color", "#FFFFFF"),
        ]
        var css = named.map { "@define-color \($0.0) \($0.1);" }.joined(separator: "\n")
        if cssVariables {
            let variables = named.map { "--\($0.0.replacingOccurrences(of: "_", with: "-")): \($0.1);" }
            css += "\n:root { " + variables.joined(separator: " ") + " }"
        }
        return css + "\n" + """
            window.background:not(.agterm-translucent) { background-color: \(p.chrome); }
            toolbarview > .top-bar, toolbarview > .bottom-bar, toolbarview > .top-bar headerbar {
                background-color: \(p.chrome); color: \(p.text); box-shadow: none; }
            headerbar .title, headerbar label.title { font-weight: 600; }
            headerbar .subtitle { color: \(p.textTertiary); }
            headerbar button.flat, headerbar button.toggle { color: \(p.textSecondary); }
            headerbar button.flat:hover, headerbar button.toggle:hover { color: \(p.text); background-color: \(p.hover); }
            headerbar button.toggle:checked { color: \(p.text); background-color: \(p.selected); }
            .agterm-sidebar { background-color: \(p.chrome); }
            .agterm-sidebar list, .agterm-sidebar row { background-color: transparent; }
            .agterm-sidebar .navigation-sidebar > row { border-radius: \(shape.row)px; }
            .agterm-sidebar row.agterm-selected {
                background-color: \(p.selected);
                box-shadow: inset 0 1px \(p.selectedRim);
                border-radius: \(shape.row)px;
            }
            .agterm-sidebar label { color: \(p.text); }
            .agterm-sidebar .agterm-session-info { color: \(p.textSecondary); }
            .agterm-sidebar #workspace-row label.heading { color: \(p.textSecondary); font-weight: 600; }
            .agterm-sidebar #workspace-row image, .agterm-sidebar #workspace-row button { color: \(p.textTertiary); }
            .agterm-sidebar button { color: \(p.text); }
            .agterm-sidebar separator { background-color: alpha(\(p.text), 0.10); }
            toolbarview.agterm-sidebar-column > .top-bar,
            toolbarview.agterm-sidebar-column > .bottom-bar { background-color: \(p.chrome); color: \(p.text); }
            toolbarview.agterm-sidebar-column > .bottom-bar button { color: \(p.textTertiary); }
            toolbarview.agterm-sidebar-column > .bottom-bar button:hover { color: \(p.text); background-color: \(p.hover); }
            paned.agterm-sidebar-split > separator {
                min-width: 1px; padding: 0 4px; background-color: transparent; background-image: none; box-shadow: none;
            }
            paned.agterm-terminal-split > separator {
                min-width: \(LinuxPaneCard.gap)px; min-height: \(LinuxPaneCard.gap)px;
                background-color: transparent; background-image: none; box-shadow: none;
            }
            .agterm-pane { background-color: \(p.chrome); }
            .agterm-pane-frame {
                border: 1px solid \(paneEdge ?? p.border); border-radius: \(shape.card)px; box-shadow: 0 0 0 \(shape.card + 2)px \(p.chrome); }
            window.agterm-translucent .agterm-pane { background-color: transparent; }
            window.agterm-translucent .agterm-pane-frame { box-shadow: none; }
            .agterm-pane.agterm-pane-focused > .agterm-pane-frame { border-color: alpha(\(p.accent), 0.65); }
            .agterm-switcher-row.agterm-switcher-current { background-color: \(p.selected); color: \(p.text); }
            popover > contents, popover > arrow {
                background-color: \(p.popover); color: \(p.text); border: 1px solid \(p.popoverBorder);
            }
            popover > contents { border-radius: \(shape.popover)px; box-shadow: 0 10px 28px \(shade), 0 1px 3px \(shade); }
            .solid-csd popover > contents { border-radius: 0; box-shadow: none; }
            popover.menu > contents { padding: 5px; }
            popover.menu modelbutton { min-height: 26px; padding: 0 10px; border-radius: \(min(shape.row, 7))px; }
            popover.menu modelbutton, popover.menu modelbutton label { color: \(p.text); }
            popover.menu modelbutton:hover, popover.menu modelbutton:focus-visible, popover.menu modelbutton:selected {
                background-color: \(p.accentFill); color: \(p.onAccent); }
            popover.menu modelbutton:hover label, popover.menu modelbutton:focus-visible label,
            popover.menu modelbutton:selected label, popover.menu modelbutton:hover arrow,
            popover.menu modelbutton:selected arrow { color: \(p.onAccent); }
            popover.menu modelbutton accelerator { color: \(p.textTertiary); margin-left: 24px; }
            popover.menu modelbutton:hover accelerator, popover.menu modelbutton:selected accelerator {
                color: alpha(\(p.onAccent), 0.75); }
            popover.menu modelbutton:disabled, popover.menu modelbutton:disabled label { color: \(p.textTertiary); }
            popover.menu separator { background-color: alpha(\(p.text), 0.10); margin: 4px 6px; }
            popover.menu .agterm-tint-swatch { min-width: 14px; min-height: 14px; padding: 0; margin: 1px;
                border-radius: 999px; border: 1px solid alpha(\(p.text), 0.18); }
            popover.menu .agterm-tint-swatch:hover { box-shadow: 0 0 0 2px \(p.popover), 0 0 0 4px \(p.accent); }
            .agterm-interface-panel > entry, searchbar > revealer > box { background-color: \(p.field); }
            window.agterm-palette-window, .agterm-interface-panel { background-color: \(p.popover); color: \(p.text); }
            .agterm-interface-panel > entry { margin: 8px 8px 4px; min-height: 34px; border-radius: \(shape.row)px; font-size: 1.08em; }
            .agterm-interface-panel list { background-color: transparent; }
            .agterm-interface-panel list > row { border-radius: \(min(shape.row, 7))px; margin: 1px 6px; padding: 5px 8px; }
            .agterm-switcher, .agterm-quick { border-radius: \(shape.popover)px; }
            .agterm-interface-panel list > row:hover { background-color: \(p.popoverHover); }
            .agterm-interface-panel list > row:selected { background-color: \(p.accentFill); }
            .agterm-interface-panel list > row:selected label { color: \(p.onAccent); }
            .agterm-interface-panel list > row:selected .dim-label { color: alpha(\(p.onAccent), 0.75); opacity: 1; }
            .agterm-interface-panel list > row .dim-label { color: \(p.textTertiary); opacity: 1; }
            """
    }
}

/// Panes are rounded cards on the chrome with a fixed gap between them and the window edge.
enum LinuxPaneCard {
    static let gap = 6
    /// Layout only; colors and radii come from the theme stylesheet. A GL surface ignores GTK's rounded clip, so the
    /// corners are masked instead: a frame overlay above the terminal spreads a chrome-colored shadow
    /// outside its rounded border, and the host's rectangular clip (`install`) keeps it off the neighbors.
    static let css = """
        .agterm-deck { margin: 0 \(gap)px \(gap)px \(gap)px; }
        """

    /// Mark `host` (a GtkOverlay holding a pane's terminal) as a card and give it its corner frame.
    @MainActor
    static func install(on host: OpaquePointer) {
        gtk_widget_add_css_class(W(host), "agterm-pane")
        gtk_widget_set_overflow(W(host), GTK_OVERFLOW_HIDDEN)
        guard let frame = OpaquePointer(gtk_box_new(GTK_ORIENTATION_VERTICAL, 0)) else { return }
        gtk_widget_add_css_class(W(frame), "agterm-pane-frame")
        gtk_widget_set_can_target(W(frame), 0)
        gtk_widget_set_can_focus(W(frame), 0)
        gtk_overlay_add_overlay(host, W(frame))
    }
}
