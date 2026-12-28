import agtermCore

package let linuxPreferencesChord = Chord(mods: [.control], key: ",")

package func isLinuxReservedChord(_ chord: Chord) -> Bool {
    isReservedMonitorChord(chord) || chord == linuxPreferencesChord
}

/// Re-resolve parsed overrides against the Linux default chord table. The shared parser already does
/// this against upstream's macOS defaults, but removing a Linux-reserved override restores a different
/// default and can expose a fresh collision. Iterate to a fixpoint because dropping one override may
/// restore another Linux default that invalidates a second override.
private func resolveLinuxBuiltinOverrides(
    _ parsed: [BuiltinAction: Chord], unbound: Set<BuiltinAction>, diagnostics: inout [KeymapDiagnostic]
) -> [BuiltinAction: Chord] {
    var candidates = parsed
    while true {
        var ownersByChord: [Chord: [BuiltinAction]] = [:]
        for action in BuiltinAction.allCases {
            if unbound.contains(action), candidates[action] == nil { continue }
            guard let chord = candidates[action] ?? action.linuxDefaultChord else { continue }
            ownersByChord[chord, default: []].append(action)
        }

        var loserAndKeeper: (BuiltinAction, BuiltinAction)?
        for owners in ownersByChord.values where owners.count > 1 {
            let defaults = owners.filter { candidates[$0] == nil }
                .sorted { $0.rawValue < $1.rawValue }
            let overrides = owners.filter { candidates[$0] != nil }
                .sorted { $0.rawValue < $1.rawValue }
            if let keeper = defaults.first, let loser = overrides.first {
                loserAndKeeper = (loser, keeper)
                break
            }
            if overrides.count > 1 {
                loserAndKeeper = (overrides[overrides.count - 1], overrides[0])
                break
            }
        }
        guard let (loser, keeper) = loserAndKeeper else { return candidates }
        let chord = candidates.removeValue(forKey: loser)
        diagnostics.append(KeymapDiagnostic(
            line: 0,
            message: "chord '\(chord?.displayString ?? "unknown")' conflicts with Linux built-in "
                + "'\(keeper.rawValue)'; \(loser.rawValue) map skipped"
        ))
    }
}

package func resolveLinuxKeymap(
    _ input: (keymap: Keymap, diagnostics: [KeymapDiagnostic])
) -> (keymap: Keymap, diagnostics: [KeymapDiagnostic]) {
    let (parsed, baseDiagnostics) = input
    var diagnostics = baseDiagnostics
    var overrides = parsed.builtinOverrides
    for (action, chord) in parsed.builtinOverrides.sorted(by: { $0.key.rawValue < $1.key.rawValue })
    where isLinuxReservedChord(chord) {
        overrides[action] = nil
        diagnostics.append(KeymapDiagnostic(
            line: 0,
            message: "chord '\(chord.displayString)' is reserved by the Linux host; \(action.rawValue) map skipped"
        ))
    }
    overrides = resolveLinuxBuiltinOverrides(
        overrides,
        unbound: parsed.builtinUnbound,
        diagnostics: &diagnostics
    )
    // Dropping an override restores that action's Linux default. Re-check custom commands against the
    // resulting Linux chord set because the shared parser validated against the upstream macOS defaults.
    let activeBuiltinChords: Set<Chord> = Set(BuiltinAction.allCases.compactMap { action -> Chord? in
        if parsed.builtinUnbound.contains(action), overrides[action] == nil { return nil }
        return overrides[action] ?? action.linuxDefaultChord
    })
    var sequences = parsed.builtinSequences
    for (action, alternatives) in parsed.builtinSequences {
        let survivors = alternatives.filter { keybind in
            !keybind.contains(where: isLinuxReservedChord)
                && !(keybind.first.map(activeBuiltinChords.contains) ?? false)
        }
        guard survivors.count != alternatives.count else { continue }
        sequences[action] = survivors
        diagnostics.append(KeymapDiagnostic(
            line: 0,
            message: "\(action.rawValue) alternative uses a Linux-reserved or active built-in shortcut and was skipped"
        ))
    }

    var commands = parsed.commands
    for index in commands.indices {
        let rawAlternatives = commands[index].shortcut.split(
            separator: "|", omittingEmptySubsequences: false
        ).map(String.init)
        let parsedAlternatives = rawAlternatives.compactMap { raw in
            parseKeybind(raw).map { (raw: raw, keybind: $0) }
        }
        guard parsedAlternatives.count == rawAlternatives.count else { continue }
        let survivors = parsedAlternatives.filter { binding in
            !binding.keybind.contains(where: isLinuxReservedChord)
                && !(binding.keybind.first.map(activeBuiltinChords.contains) ?? false)
        }
        guard survivors.count != parsedAlternatives.count else { continue }
        diagnostics.append(KeymapDiagnostic(
            line: 0,
            message: "command '\(commands[index].name)' has a Linux-reserved or active built-in alternative; binding skipped"
        ))
        commands[index].shortcut = survivors.map(\.raw).joined(separator: "|")
    }
    return (
        Keymap(
            builtinOverrides: overrides,
            commands: commands,
            builtinSequences: sequences,
            builtinUnbound: parsed.builtinUnbound,
            builtinRepeating: parsed.builtinRepeating,
            globalHotkey: parsed.globalHotkey,
            openers: parsed.openers
        ),
        diagnostics
    )
}

extension BuiltinAction {
    package var linuxDefaultChord: Chord? {
        switch self {
        case .newWindow: return Chord(mods: [.control, .shift], key: "n")
        case .newWorkspace: return Chord(mods: [.control, .shift], key: "w")
        case .newSession: return Chord(mods: [.control, .shift], key: "t")
        case .openDirectory: return Chord(mods: [.control, .shift], key: "o")
        case .closeSession: return Chord(mods: [.control, .shift], key: "q")
        case .toggleSplit: return Chord(mods: [.control, .shift], key: "d")
        case .dashboard: return Chord(mods: [.control, .shift], key: "m")
        case .toggleScratch: return Chord(mods: [.control, .shift], key: "j")
        case .toggleSearch: return Chord(mods: [.control, .shift], key: "f")
        case .toggleSidebar: return Chord(mods: [.control, .shift], key: "s")
        case .toggleFlag: return Chord(mods: [.control, .shift], key: "g")
        case .quickTerminal: return Chord(mods: [.control], key: "`")
        case .sessionPalette: return Chord(mods: [.control], key: "p")
        case .commandPalette: return Chord(mods: [.control, .shift], key: "p")
        // Ctrl+Shift+O belongs to Open Directory on Linux. Keep the custom-command palette keyless so
        // restoring a reserved Open Directory override cannot create a default-vs-default collision.
        case .customCommandPalette: return nil
        case .attachRemote: return Chord(mods: [.control, .shift], key: "r")
        case .attachRemoteAttention: return Chord(mods: [.control, .option, .shift], key: "r")
        case .sessionBack: return Chord(mods: [.control, .shift], key: "[")
        case .sessionForward: return Chord(mods: [.control, .shift], key: "]")
        case .toggleOverlay: return Chord(mods: [.control, .option], key: "j")
        case .showAttention: return Chord(mods: [.control, .shift], key: "i")
        default: return nil
        }
    }
}
