@testable import SliceKit
import XCTest

/// ASA towers peeled off the U1's bed after a few layers (2026-12): no U1 ASA profile, so a Bambu one with 35–80 %
/// fan was used, 100 °C bed, 200 mm/s outer walls and a 4 mm brim. These tests pin the fix.
final class WarpGuardTests: XCTestCase {
    func testU1FindsSnapmakersOwnProfiles() throws {
        for type in ["ASA", "ABS", "PETG", "PLA", "TPU"] {
            let f = try XCTUnwrap(FilamentLibrary.bestMatch(type: type, vendor: "Snapmaker", printer: .snapmakerU1))
            XCTAssertEqual(f.name, "Snapmaker \(type)", type)
        }
        let asa = try XCTUnwrap(FilamentLibrary.bestMatch(type: "ASA", printer: .snapmakerU1))
        XCTAssertEqual(asa.name, "Snapmaker ASA", "without a brand the U1 still gets Snapmaker's ASA, not a CF variant")
    }

    func testRulesOnlyTightenWarpingMaterials() {
        var asa = Filament.pla
        asa.type = "ASA"; asa.fanSpeed = 0.8; asa.fanMinSpeed = 0.5; asa.overhangFanSpeed = 1; asa.fanOffLayers = 1
        asa.bedTemp = 100; asa.firstLayerBedTemp = 100
        let g = asa.warpGuarded()
        XCTAssertEqual(g.fanSpeed, 0.3); XCTAssertEqual(g.fanMinSpeed, 0.3); XCTAssertEqual(g.overhangFanSpeed, 0.4)
        XCTAssertEqual(g.fanOffLayers, 3); XCTAssertEqual(g.bedTemp, 105); XCTAssertEqual(g.firstLayerBedTemp, 105)
        XCTAssertEqual(Filament.pla.warpGuarded(), Filament.pla, "PLA stays untouched")
        for t in ["PETG", "PCTG", "TPU", "PLA-CF"] { var f = Filament.pla; f.type = t; XCTAssertFalse(f.isWarpProne, t) }
        for t in ["ABS", "ASA-CF", "PC", "PA-CF", "PA6-GF", "PPS"] { var f = Filament.pla; f.type = t; XCTAssertTrue(f.isWarpProne, t) }
    }

    func testAsaTemperatureTowerOnHeadTwo() throws {
        var base = PrintSettings(printer: .snapmakerU1)
        let pla = FilamentLibrary.bestMatch(type: "PLA", vendor: "Snapmaker", printer: .snapmakerU1)!
        let asa = FilamentLibrary.bestMatch(type: "ASA", vendor: "Snapmaker", printer: .snapmakerU1)!
        base.filaments = [pla, asa, pla, pla]
        let plan = CalibrationFactory.plan(.temperature, filament: asa, base: base, tool: 1)
        XCTAssertEqual(plan.settings.brimWidth, Filament.warpBrimWidth)
        let arranged = try XCTUnwrap(PlateArranger.arrange([plan.object], bedSize: plan.settings.bedSize))
        let gcode = try SliceJob(name: plan.name, objects: arranged, settings: plan.settings).run().gcode
        let lines = gcode.split(separator: "\n")

        XCTAssertTrue(lines.contains("M140 S100") || lines.contains("M190 S100"), "ASA on the U1: bed at its 100 °C limit")
        XCTAssertFalse(lines.contains { $0.hasPrefix("M140 S1") && $0 != "M140 S100" && $0.count > 8 }, "never above 100 °C on the U1")
        // From the first layer on (the U1's start sequence cools the nozzle with full fan while wiping).
        let printing = lines.drop { !$0.hasPrefix(";LAYER_CHANGE") }
        let fans = printing.compactMap { $0.hasPrefix("M106 S") ? Int($0.dropFirst(6).prefix { $0.isNumber }) : nil }
        XCTAssertFalse(fans.isEmpty)
        XCTAssertLessThanOrEqual(fans.max() ?? 255, Int(0.4 * 255) + 1, "no strong cooling on ASA, also not on overhangs")
        XCTAssertTrue(gcode.contains(";TYPE:Brim"))

        // Outer walls at most 100 mm/s (F6000).
        var role = ""
        var fastest = 0
        for l in lines {
            if l.hasPrefix(";TYPE:") { role = String(l.dropFirst(6)); continue }
            guard role == "Outer wall", l.hasPrefix("G1 "), l.contains(" E"), let r = l.range(of: " F") else { continue }
            fastest = max(fastest, Int(l[r.upperBound...].prefix { $0.isNumber }) ?? 0)
        }
        XCTAssertGreaterThan(fastest, 0)
        XCTAssertLessThanOrEqual(fastest, 6000)
    }

    func testPlaPrintsAreNotSlowedByAsaInAnotherHead() throws {
        var s = PrintSettings(printer: .snapmakerU1)
        let pla = FilamentLibrary.bestMatch(type: "PLA", vendor: "Snapmaker", printer: .snapmakerU1)!
        let asa = FilamentLibrary.bestMatch(type: "ASA", vendor: "Snapmaker", printer: .snapmakerU1)!
        s.filaments = [pla, asa, pla, pla]
        let eff = s.effective
        XCTAssertEqual(eff.filaments[0], pla, "head 1 PLA keeps its profile")
        XCTAssertNil(eff.filaments[0].warpSpeedLimit(isOuterWall: true))
        XCTAssertEqual(eff.filaments[1].warpSpeedLimit(isOuterWall: true), 100)
    }
}

extension WarpGuardTests {
    func testCloudJobForAsaUsesWarpRulesOnlyForTheAsaHead() throws {
        var s = PrintSettings(printer: .snapmakerU1)
        let pla = FilamentLibrary.bestMatch(type: "PLA", vendor: "Snapmaker", printer: .snapmakerU1)!
        var asa = FilamentLibrary.bestMatch(type: "ASA", vendor: "Snapmaker", printer: .snapmakerU1)!
        asa.fanSpeed = 0.35; asa.overhangFanSpeed = 0.8; asa.bedTemp = 100   // the old, wrong values
        s.filaments = [pla, asa, pla, pla]
        s.brimWidth = 0
        func manifest(tool: Int) throws -> [String: Any] {
            let job = try OrcaJob(objects: [ModelObject(name: "Turm", mesh: Fixtures.box(20, 20, 40), tool: tool)], settings: s, name: "Turm")
            return try XCTUnwrap(JSONSerialization.jsonObject(with: job.manifest) as? [String: Any])
        }
        let onAsa = try manifest(tool: 1)
        let process = try XCTUnwrap(onAsa["process"] as? [String: String])
        XCTAssertEqual(process["brim_type"], "auto_brim")
        XCTAssertLessThanOrEqual(Double(process["outer_wall_speed"] ?? "999")!, 100)
        let filaments = try XCTUnwrap(onAsa["filaments"] as? [[String: Any]])
        let asaOverrides = try XCTUnwrap(filaments[1]["overrides"] as? [String: String])
        XCTAssertLessThanOrEqual(Int(asaOverrides["fan_max_speed"]!)!, 30)
        XCTAssertLessThanOrEqual(Int(asaOverrides["overhang_fan_speed"]!)!, 40)
        XCTAssertEqual(Int(asaOverrides["textured_plate_temp"]!)!, 100, "U1 bed limit")

        let onPla = try XCTUnwrap(manifest(tool: 0)["process"] as? [String: String])
        XCTAssertEqual(onPla["brim_type"], "no_brim", "PLA job is not touched although ASA sits in head 2")
        XCTAssertGreaterThan(Double(onPla["outer_wall_speed"] ?? "0")!, 100)
    }
}
