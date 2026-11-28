@testable import SliceKit
import XCTest

final class BambuA1Tests: XCTestCase {
    private func slice(_ s: PrintSettings, objects: [ModelObject]) throws -> SliceJob.Output {
        let arranged = try XCTUnwrap(PlateArranger.arrange(objects, bedSize: s.bedSize))
        return try SliceJob(name: "a1", objects: arranged, settings: s).run()
    }

    func testMachineProfileAndFilaments() {
        let m = PrinterModel.bambuA1.machine
        XCTAssertEqual(m.bedSize, 256)
        XCTAssertEqual(m.maxHeight, 256)
        XCTAssertEqual(m.multiMaterial, .filamentSwitcher)
        XCTAssertFalse(m.enclosed)
        XCTAssertTrue(PrinterModel.bambuP1S.machine.enclosed)
        XCTAssertTrue(PrinterModel.bambuA1.isBambu)
        XCTAssertFalse(PrinterModel.kobraS1.isBambu)
        XCTAssertEqual(PrinterModel.bambuA1.shortName, "A1")
        let own = FilamentLibrary.entries(for: .bambuA1).filter { $0.scope == "a1" }
        XCTAssertGreaterThan(own.count, 50)
        XCTAssertTrue(own.allSatisfy { $0.filament.source.hasSuffix("@BBL A1") }, "Bambu's A1 presets, not the A1 mini's")
        XCTAssertFalse(FilamentLibrary.entries(for: .bambuP1S).contains { $0.scope == "a1" }, "A1 profiles stay with the A1")
        let pla = FilamentLibrary.defaultFilament(for: .bambuA1)
        XCTAssertTrue(pla.type.hasPrefix("PLA"))
        // The A1 profile differs from the P1S one (bed temperature of PLA Basic: 65 vs 55 °C).
        let a1Basic = own.first { $0.filament.name == "Bambu PLA Basic" }?.filament
        XCTAssertEqual(a1Basic?.bedTemp, 65)

        let s = PrintSettings(printer: .bambuA1)
        XCTAssertEqual(s.acceleration, 6000)
        XCTAssertEqual(s.travelSpeed, 700)
        XCTAssertEqual(s.plateType, .texturedPEI)
    }

    func testSingleColourGCodeFollowsTheA1Profile() throws {
        var s = PrintSettings(printer: .bambuA1)
        s.filaments[0] = FilamentLibrary.defaultFilament(for: .bambuA1)
        let out = try slice(s, objects: [ModelObject(name: "Würfel", mesh: Fixtures.box(20, 20, 6))])
        let g = out.gcode
        for needed in [";===== machine: A1", "M620 S0A", "T0\n", "G29 A1 X", "M73 P", "M73 L1", "M991 S0 P0", "M1007 S1 ; turn on mass estimation",
                       "M1002 judge_flag extrude_cali_flag", "M620 S255", "T255", "M1006 W", "M1002 set_gcode_claim_speed_level : 0",
                       "; printer_model = Bambu Lab A1", "; nozzle_type = stainless_steel"] {
            XCTAssertTrue(g.contains(needed), "missing \(needed)")
        }
        XCTAssertTrue(g.contains("G29.1 Z-0.02"), "textured PEI z trim of the A1")
        XCTAssertFalse(g.contains("G29.1 Z-0.04"), "not the P1S trim")
        for foreign in ["SET_PRESSURE_ADVANCE", "SET_VELOCITY_LIMIT", "BED_MESH_CALIBRATE", "SM_PRINT", "G9111", "SET_PRINT_STATS_INFO",
                        "M710 A1 S255", "machine: P1S", "{"] {
            XCTAssertFalse(g.contains(foreign), "\(foreign) does not belong in an A1 file")
        }
        XCTAssertNil(g.range(of: #"\[[a-z]+_[a-z_]+\]"#, options: .regularExpression), "a template placeholder was left in the file")
        // Bed and nozzle temperatures come from the filament.
        let bed = s.filaments[0].bedTemp(for: .texturedPEI, firstLayer: true)
        XCTAssertTrue(g.contains("M140 S\(bed)\n"))
        XCTAssertTrue(g.contains("M190 S\(bed); ensure bed temp"))
        XCTAssertTrue(g.contains("M620.1 E F\(Int(s.filaments[0].maxVolumetricSpeed / 2.4053 * 60)) T\(s.filaments[0].nozzleTempMax)"))
        // Heated and levelled before the first layer.
        let levelling = try XCTUnwrap(g.range(of: "G29 A1 X")).lowerBound
        let firstLayer = try XCTUnwrap(g.range(of: ";LAYER_CHANGE")).lowerBound
        XCTAssertLessThan(levelling, firstLayer)
    }

    func testLevelingOffHomesInstead() throws {
        var s = PrintSettings(printer: .bambuA1)
        s.enableBedLeveling = false
        s.plateType = .coolPlate
        let out = try slice(s, objects: [ModelObject(name: "Würfel", mesh: Fixtures.box(20, 20, 4))])
        XCTAssertFalse(out.gcode.contains("G29 A1"))
        XCTAssertTrue(out.gcode.contains("M1002 gcode_claim_action : 13\nG28\n"))
        XCTAssertFalse(out.gcode.contains("G29.1 Z-0.02"))
        XCTAssertTrue(out.gcode.contains("; curr_bed_type = Cool Plate"))
    }

    func testMultiColourUsesTheAMSLiteChange() throws {
        var s = PrintSettings(printer: .bambuA1)
        s.filaments[1] = s.filaments[0]
        let a = ModelObject(name: "A", mesh: Fixtures.box(20, 20, 4), tool: 0)
        let b = ModelObject(name: "B", mesh: Fixtures.box(20, 20, 4), tool: 1)
        let out = try slice(s, objects: [a, b])
        let g = out.gcode
        for needed in ["M620 S1A", "M621 S1A", "T1\n", "G1 X267 F18000", "M620.10 A1 F", "M1007 S0 ; turn off mass estimation"] {
            XCTAssertTrue(g.contains(needed), "missing \(needed)")
        }
        XCTAssertGreaterThan(out.estimate.toolChanges, 0)
        XCTAssertTrue(s.usesPrimeTower, "the colour is purged on the tower")
    }

    func testOpenPrinterAndTPUAdvice() {
        let objects = [ModelObject(name: "A", mesh: Fixtures.box(10, 10, 10))]
        var abs = PrintSettings(printer: .bambuA1)
        abs.filaments[0].type = "ABS"
        XCTAssertTrue(PrintAdvisor.recommendations(objects: objects, settings: abs).contains { $0.id == "open-printer" })
        var p1s = PrintSettings(printer: .bambuP1S)
        p1s.filaments[0].type = "ABS"
        XCTAssertFalse(PrintAdvisor.recommendations(objects: objects, settings: p1s).contains { $0.id == "open-printer" }, "the P1S is enclosed")
        XCTAssertFalse(PrintAdvisor.recommendations(objects: objects, settings: PrintSettings(printer: .bambuA1)).contains { $0.id == "open-printer" }, "PLA is fine")

        var tpu = PrintSettings(printer: .bambuA1)
        tpu.filaments[0].type = "TPU"
        let tips = PrintAdvisor.materialAdvice(objects: objects, settings: tpu, usedTools: [0], dryerHumidity: nil)
        XCTAssertTrue(tips.contains { $0.id == "a1-tpu" })
        XCTAssertFalse(tips.contains { $0.id == "community-p1s-start" })
    }

    func testA1GetsTheExpertOptionsWithItsOwnDefaults() {
        XCTAssertGreaterThan(SlicerOptionCatalog.options(for: .bambuA1).count, 250)
        XCTAssertEqual(SlicerOptionCatalog.option("travel_speed")?.vendor[.bambuA1], "700")
        XCTAssertEqual(SlicerOptionCatalog.option("travel_speed")?.vendor[.bambuP1S], "500")
        XCTAssertEqual(SlicerOptionCatalog.option("default_acceleration")?.vendor[.bambuA1], "6000")
        XCTAssertEqual(SlicerOptionAdvisor.vendorName(.bambuA1), "Bambu Lab")
    }
}
