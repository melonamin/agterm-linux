import Foundation
import agtermCore

@MainActor
extension AppController {
    func setSidebarDensity(_ mode: ControlSidebarDensityMode) -> ControlResponse {
        let settingsStore = linuxSettingsStore()
        var settings = settingsStore.load()
        let next: SidebarDensity = switch mode {
        case .standard: .standard
        case .compact: .compact
        case .toggle: settings.effectiveSidebarDensity == .standard ? .compact : .standard
        }
        settings.sidebarDensity = next == .standard ? nil : next.rawValue
        do { try settingsStore.save(settings) } catch { return err(LinuxSettingsStore.failure(error, saving: "sidebar density")) }
        for controller in gWindows.values {
            controller.applySidebarFontSize()
            controller.syncSidebar(force: true)
        }
        return ControlResponse(ok: true, result: ControlResult(text: next.rawValue))
    }

    func setFlaggedViewLayout(_ mode: ControlFlaggedLayoutMode) -> ControlResponse {
        let settingsStore = linuxSettingsStore()
        var settings = settingsStore.load()
        let current = settings.effectiveFlaggedViewLayout
        let layout: FlaggedViewLayout = switch mode {
        case .flat: .flat
        case .plain: .plain
        case .tree: .tree
        case .toggle: current == .tree ? .flat : .tree
        }
        if current != layout {
            settings.flaggedViewLayout = layout == .flat ? nil : layout.rawValue
            do {
                try settingsStore.save(settings)
            } catch {
                return err(LinuxSettingsStore.failure(error, saving: "flagged view layout"))
            }
            library.setFlaggedLayout(layout)
            for controller in gWindows.values {
                controller.syncSidebar(force: true)
            }
        }
        return ControlResponse(ok: true, result: ControlResult(text: layout.rawValue))
    }
}

extension AppController {
    func setSidebarWorkspaceWeight(_ weight: SidebarWorkspaceWeight) -> ControlResponse {
        let persistence = linuxSettingsStore()
        var settings = persistence.load()
        settings.sidebarWorkspaceWeight = weight == .medium ? nil : weight.rawValue
        do { try persistence.save(settings) } catch { return err(LinuxSettingsStore.failure(error, saving: "workspace name weight")) }
        for controller in gWindows.values {
            controller.applySidebarFontSize()
            controller.syncSidebar(force: true)
        }
        return ControlResponse(ok: true, result: ControlResult(text: weight.rawValue))
    }
}
