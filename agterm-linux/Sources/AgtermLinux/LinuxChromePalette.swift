import Foundation

/// The window chrome's surfaces, derived from the terminal theme so every theme gets the same hierarchy:
/// chrome (window, header bars, sidebar, the gaps between panes) sits a shade off the terminal, the
/// terminal is a card, and menus float one step lighter on dark themes. Neutral fills mark selection;
/// the accent is reserved for focus and attention. Text tones are mixed toward the background and
/// then backed off until they hold a WCAG floor on every surface they appear on, which is what keeps
/// light themes as readable as dark ones.
struct LinuxChromePalette: Equatable, Sendable {
    let isDark: Bool
    let card: String
    let chrome: String
    let text: String
    let textSecondary: String
    let textTertiary: String
    let border: String
    let hover: String
    let selected: String
    let selectedRim: String
    let popover: String
    let popoverBorder: String
    let popoverHover: String
    let field: String
    let accent: String
    /// The accent as a fill under text (menu hover, the selected palette row): pastel theme blues are
    /// deepened until white text holds on them, as Rex's own selection does.
    let accentFill: String
    let onAccent: String
    /// libadwaita's destructive red for this brightness, pushed toward the text until it reads on every
    /// surface, including its own tinted button fill; the stock values assume the system scheme.
    let destructive: String
    let destructiveFill: String

    /// `chromeShift` is the Sidebar Tint setting's wash (`AppSettings.sidebarShiftAmount`), applied on top
    /// of the derived chrome so the setting keeps its meaning.
    init(background: String, foreground: String, accent preferredAccent: String?, chromeShift: Double = 0) {
        let card = Self.normalized(background) ?? "#1E1E1E"
        let fg = Self.normalized(foreground) ?? (Self.luminance(card) < 0.5 ? "#FFFFFF" : "#000000")
        let dark = Self.luminance(card) < Self.luminance(fg)
        isDark = dark
        self.card = card
        text = fg
        let baseChrome = dark ? Self.mix(card, "#000000", 0.28) : Self.mix(card, fg, 0.045)
        let chrome = ThemeColorResolver.shiftedHex(baseChrome, amount: chromeShift).uppercased()
        self.chrome = chrome
        border = Self.mix(card, fg, dark ? 0.10 : 0.13)
        hover = Self.mix(chrome, fg, 0.06)
        selected = Self.mix(chrome, fg, dark ? 0.13 : 0.10)
        selectedRim = Self.mix(chrome, fg, dark ? 0.20 : 0.16)
        let popover = dark ? Self.mix(card, fg, 0.07) : Self.mix(card, "#FFFFFF", 0.7)
        self.popover = popover
        popoverBorder = Self.mix(popover, fg, dark ? 0.16 : 0.14)
        popoverHover = Self.mix(popover, fg, 0.09)
        field = Self.mix(popover, fg, 0.07)
        let surfaces = [card, chrome, popover]
        textSecondary = Self.readableMix(fg, toward: card, amount: 0.38, on: surfaces, minimum: 4.5)
        textTertiary = Self.readableMix(fg, toward: card, amount: 0.58, on: surfaces, minimum: 2.6)
        let accent = Self.accent(preferred: preferredAccent, card: card, chrome: chrome)
        self.accent = accent
        let fill = Self.deepened(accent, forWhiteText: 4.0)
        accentFill = fill
        onAccent = Self.contrast(fill, "#FFFFFF") >= 3 ? "#FFFFFF" : (dark ? chrome : "#000000")
        let red = dark ? "#FF7B63" : "#C30000"
        destructive = Self.legible(red, toward: fg, on: surfaces + [Self.mix(popover, red, 0.15)], minimum: 4.5)
        destructiveFill = Self.deepened(dark ? "#C01C28" : "#E01B24", forWhiteText: 4.5)
    }

    private static func legible(_ color: String, toward fg: String, on surfaces: [String], minimum: Double) -> String {
        var t = 0.0
        while t < 1 {
            let candidate = mix(color, fg, t)
            if surfaces.allSatisfy({ contrast(candidate, $0) >= minimum }) { return candidate }
            t += 0.04
        }
        return normalized(fg) ?? fg
    }

    private static func deepened(_ color: String, forWhiteText minimum: Double) -> String {
        var t = 0.0
        while t <= 0.5 {
            let candidate = mix(color, "#000000", t)
            if contrast(candidate, "#FFFFFF") >= minimum { return candidate }
            t += 0.04
        }
        return mix(color, "#000000", 0.5)
    }

    /// The theme's blue when it reads against the card, else a fixed blue that does.
    private static func accent(preferred: String?, card: String, chrome: String) -> String {
        if let preferred = preferred.flatMap(normalized),
           contrast(preferred, card) >= 3, contrast(preferred, chrome) >= 3 { return preferred }
        return luminance(card) < 0.5 ? "#5294E2" : "#1C71D8"
    }

    // MARK: - Color math (sRGB hex, `#RRGGBB`)

    static func normalized(_ hex: String) -> String? {
        rgb(hex).map { String(format: "#%02X%02X%02X", Int($0.r.rounded()), Int($0.g.rounded()), Int($0.b.rounded())) }
    }

    static func rgb(_ hex: String) -> (r: Double, g: Double, b: Double)? {
        let trimmed = hex.trimmingCharacters(in: .whitespaces)
        guard trimmed.hasPrefix("#") else { return nil }
        let digits = trimmed.dropFirst()
        guard digits.count == 6, let value = Int(digits, radix: 16) else { return nil }
        return (Double((value >> 16) & 0xFF), Double((value >> 8) & 0xFF), Double(value & 0xFF))
    }

    /// `a` moved toward `b` by `t` (0 = a, 1 = b).
    static func mix(_ a: String, _ b: String, _ t: Double) -> String {
        guard let x = rgb(a), let y = rgb(b) else { return a }
        func channel(_ p: Double, _ q: Double) -> Int { max(0, min(255, Int((p + (q - p) * t).rounded()))) }
        return String(format: "#%02X%02X%02X", channel(x.r, y.r), channel(x.g, y.g), channel(x.b, y.b))
    }

    static func luminance(_ hex: String) -> Double {
        guard let c = rgb(hex) else { return 0 }
        func linear(_ v: Double) -> Double {
            let s = v / 255
            return s <= 0.03928 ? s / 12.92 : pow((s + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * linear(c.r) + 0.7152 * linear(c.g) + 0.0722 * linear(c.b)
    }

    /// WCAG contrast ratio, 1 to 21.
    static func contrast(_ a: String, _ b: String) -> Double {
        let (x, y) = (luminance(a), luminance(b))
        return (max(x, y) + 0.05) / (min(x, y) + 0.05)
    }

    /// `fg` mixed toward `bg` by `amount`, backed off toward `fg` until it holds `minimum` contrast on
    /// every surface in `on`.
    static func readableMix(_ fg: String, toward bg: String, amount: Double, on surfaces: [String],
                            minimum: Double) -> String {
        var t = amount
        while t > 0 {
            let candidate = mix(fg, bg, t)
            if surfaces.allSatisfy({ contrast(candidate, $0) >= minimum }) { return candidate }
            t -= 0.02
        }
        return normalized(fg) ?? fg
    }
}
