import Foundation

/// Supported printers. Values come from the official OrcaSlicer profiles.
public enum PrinterModel: String, Codable, CaseIterable, Sendable, Identifiable {
    case snapmakerU1
    case kobraS1
    case bambuP1S
    case bambuA1

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .snapmakerU1: return "Snapmaker U1"
        case .kobraS1: return "Anycubic Kobra S1"
        case .bambuP1S: return "Bambu Lab P1S"
        case .bambuA1: return "Bambu Lab A1"
        }
    }

    /// Short name for narrow places (segmented pickers).
    public var shortName: String {
        switch self {
        case .snapmakerU1: return "U1"
        case .kobraS1: return "Kobra S1"
        case .bambuP1S: return "P1S"
        case .bambuA1: return "A1"
        }
    }

    public var machine: MachineProfile {
        switch self {
        case .snapmakerU1: return .snapmakerU1
        case .kobraS1: return .kobraS1
        case .bambuP1S: return .bambuP1S
        case .bambuA1: return .bambuA1
        }
    }

    /// Bambu Lab printers: LAN mode (MQTT + FTPS), Bambu G-code, AMS.
    public var isBambu: Bool { self == .bambuP1S || self == .bambuA1 }
}

/// How a printer handles several materials.
public enum MultiMaterialKind: String, Codable, Sendable {
    /// Four independent tool heads (Snapmaker U1) – no purge needed.
    case toolChanger
    /// One nozzle fed by a filament switcher (Anycubic ACE Pro) – needs purging.
    case filamentSwitcher
}

public struct MachineProfile: Equatable, Sendable {
    public var model: PrinterModel
    public var bedSize: Double
    public var maxHeight: Double
    public var toolCount: Int
    public var multiMaterial: MultiMaterialKind
    /// Name used in the filament library for printer-specific profiles.
    public var filamentScope: String
    public var supportsPlateTypes: [PlateType]
    /// Short label for slots: "T1" on the U1, "Slot 1" on the ACE.
    public var slotLabel: String
    /// False for open printers (A1): materials that need warm, still air (ABS, ASA, PC, PA) warp and smell there.
    public var enclosed = true
    /// Highest bed temperature the firmware accepts (°C). The U1's Klipper config says max_temp 100 for heater_bed:
    /// a higher M140 is rejected, so vendor profiles with 110 °C (Snapmaker ASA/ABS @U1) must be capped. nil = no cap.
    public var maxBedTemp: Int? = nil

    public static let snapmakerU1 = MachineProfile(
        model: .snapmakerU1, bedSize: 270, maxHeight: 270, toolCount: 4, multiMaterial: .toolChanger,
        filamentScope: "u1", supportsPlateTypes: PlateType.allCases, slotLabel: "Kopf ", maxBedTemp: 100
    )

    public static let kobraS1 = MachineProfile(
        model: .kobraS1, bedSize: 250, maxHeight: 250, toolCount: 4, multiMaterial: .filamentSwitcher,
        filamentScope: "kobraS1", supportsPlateTypes: PlateType.allCases, slotLabel: "Slot "
    )

    public static let bambuP1S = MachineProfile(
        model: .bambuP1S, bedSize: 256, maxHeight: 250, toolCount: 4, multiMaterial: .filamentSwitcher,
        filamentScope: "p1s", supportsPlateTypes: PlateType.allCases, slotLabel: "AMS "
    )

    /// Bambu Lab A1 (open bed slinger, optional AMS lite), from "Bambu Lab A1 0.4 nozzle".
    public static let bambuA1 = MachineProfile(
        model: .bambuA1, bedSize: 256, maxHeight: 256, toolCount: 4, multiMaterial: .filamentSwitcher,
        filamentScope: "a1", supportsPlateTypes: PlateType.allCases, slotLabel: "AMS ", enclosed: false
    )

    /// Process defaults from "0.20mm Standard" of the respective Orca profile.
    func applyDefaults(to s: inout PrintSettings) {
        switch model {
        case .snapmakerU1:
            s.firstLayerHeight = 0.25
            s.travelSpeed = 500
            s.firstLayerInfillSpeed = 105
            s.retractSpeed = 30
            s.primeTower = false
            s.skirtLoops = 1
            s.elephantFootCompensation = 0.15
            s.wallOrder = .innerOuter
        case .kobraS1:
            s.firstLayerHeight = 0.2
            s.travelSpeed = 300
            s.firstLayerInfillSpeed = 80
            s.retractSpeed = 40
            s.primeTower = true
            s.skirtLoops = 0
            s.elephantFootCompensation = 0.075
            s.wallOrder = .outerInner
            s.plateType = .texturedPEI
            s.enableTimelapse = false
        case .bambuP1S:
            s.firstLayerHeight = 0.2
            s.travelSpeed = 500
            s.firstLayerInfillSpeed = 105
            s.retractSpeed = 30
            s.primeTower = true
            s.skirtLoops = 0
            s.elephantFootCompensation = 0.15
            s.wallOrder = .innerOuter
            s.plateType = .texturedPEI
            s.enableTimelapse = false
        case .bambuA1:
            // "0.20mm Standard @BBL A1": lower acceleration than the P1S (the bed carries the print), faster travel.
            s.firstLayerHeight = 0.2
            s.travelSpeed = 700
            s.firstLayerInfillSpeed = 105
            s.retractSpeed = 30
            s.acceleration = 6000
            s.primeTower = true
            s.skirtLoops = 0
            s.elephantFootCompensation = 0.075
            s.wallOrder = .innerOuter
            s.plateType = .texturedPEI
            s.enableTimelapse = false
        }
    }
}
