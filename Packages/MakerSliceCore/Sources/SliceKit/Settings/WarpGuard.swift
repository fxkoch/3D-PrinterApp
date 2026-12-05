import Foundation

/// Rules for materials that shrink a lot while cooling (ASA, ABS, PC, PA …). Printed like PLA they peel off the bed
/// after a few layers: strong part cooling and fast walls pull the lower layers up, and a cold bed cannot hold them.
/// The rules only tighten a profile (never loosen it) and only for the head that prints that material.
public extension Filament {
    /// Material families that warp unless printed warm and slowly.
    var isWarpProne: Bool {
        let t = type.uppercased()
        // "PCTG" and "PETG" are not matched: they start with other letters or have no separator after "PC".
        return ["ASA", "ABS", "PC", "PA", "PPA", "PPS", "HIPS"].contains { t == $0 || t.hasPrefix($0 + "-") || t.hasPrefix($0 + " ") }
            || t.hasPrefix("PA6") || t.hasPrefix("PA12")
    }

    /// Highest part-cooling fan for normal layers (0…1).
    static let warpFanLimit = 0.3
    /// Highest fan for bridges and overhangs.
    static let warpOverhangFanLimit = 0.4
    /// Layers printed without part cooling.
    static let warpFanOffLayers = 3
    /// Outer walls slower: less pull on the cooling layers below, better surface on ASA/ABS.
    static let warpOuterWallSpeed = 100.0
    /// Everything else on these materials.
    static let warpOtherSpeed = 150.0
    /// Brim for calibration towers and other narrow prints in these materials (mm).
    static let warpBrimWidth = 8.0

    /// The profile with the warp rules applied (unchanged for other materials).
    /// - Parameter maxBed: the printer's bed limit; ASA/ABS are raised to 105 °C only where the bed allows it.
    func warpGuarded(maxBed: Int? = nil) -> Filament {
        guard isWarpProne else { return self }
        var f = self
        f.fanOffLayers = max(f.fanOffLayers, Self.warpFanOffLayers)
        f.fanSpeed = min(f.fanSpeed, Self.warpFanLimit)
        f.fanMinSpeed = min(f.fanMinSpeed, f.fanSpeed)
        f.overhangFanSpeed = min(f.overhangFanSpeed, Self.warpOverhangFanLimit)
        let t = type.uppercased()
        if t.hasPrefix("ASA") || t.hasPrefix("ABS") {
            // Textured PEI holds ASA/ABS reliably only from about 105 °C; 110 °C is Snapmaker's own ASA value.
            let target = min(105, maxBed ?? 105)
            f.bedTemp = max(f.bedTemp, target)
            f.firstLayerBedTemp = max(f.firstLayerBedTemp, target)
        }
        return f
    }

    /// Bed temperatures capped at the printer's limit (also for PLA/PETG profiles, harmless there).
    func cappedBed(_ maxBed: Int?) -> Filament {
        guard let maxBed else { return self }
        var f = self
        f.bedTemp = min(f.bedTemp, maxBed)
        f.firstLayerBedTemp = min(f.firstLayerBedTemp, maxBed)
        f.smoothPlateBedTemp = min(f.smoothPlateBedTemp, maxBed)
        return f
    }

    /// Speed limit (mm/s) for an extrusion of this material, or nil when there is none.
    func warpSpeedLimit(isOuterWall: Bool) -> Double? {
        guard isWarpProne else { return nil }
        return isOuterWall ? Self.warpOuterWallSpeed : Self.warpOtherSpeed
    }
}
