@testable import PrinterKit
import XCTest

final class BambuModelTests: XCTestCase {
    private func sliceInfo(_ package: Data) -> String {
        // Stored (uncompressed) ZIP: the XML is readable as is.
        String(decoding: package, as: UTF8.self)
    }

    func testPackageCarriesTheModelOfTheFile() {
        let a1 = Data("; HEADER_BLOCK_START\n; printer_model = Bambu Lab A1\nG1 X10\n".utf8)
        XCTAssertTrue(sliceInfo(BambuPackage.make(gcode: a1, name: "a")).contains(#"key="printer_model_id" value="N2S""#))
        // The header wins over the printer the file is sent to (the printer would refuse it – the client stops earlier).
        XCTAssertTrue(sliceInfo(BambuPackage.make(gcode: a1, name: "a", modelID: "C12")).contains(#"value="N2S""#))
        let p1s = Data("; printer_model = Bambu Lab P1S\n".utf8)
        XCTAssertTrue(sliceInfo(BambuPackage.make(gcode: p1s, name: "p")).contains(#"value="C12""#))
        // No header (other slicers, hand-written files): the printer's own model, else the P1S as before.
        let plain = Data("G28\nG1 X10\n".utf8)
        XCTAssertTrue(sliceInfo(BambuPackage.make(gcode: plain, name: "x", modelID: "N2S")).contains(#"value="N2S""#))
        XCTAssertTrue(sliceInfo(BambuPackage.make(gcode: plain, name: "x")).contains(#"value="C12""#))
        XCTAssertEqual(BambuPackage.info(fromGCode: a1).printerModel, "Bambu Lab A1")
    }

    func testModelNamesAndSerials() {
        XCTAssertEqual(BambuModel.modelID(forName: "Bambu Lab A1"), "N2S")
        XCTAssertNil(BambuModel.modelID(forName: "Bambu Lab A1 mini"), "not supported, keeps the printer's own ID")
        XCTAssertEqual(BambuModel.modelID(for: "bambuA1"), "N2S")
        XCTAssertEqual(BambuModel.modelID(for: "bambuP1S"), "C12")
        XCTAssertNil(BambuModel.modelID(for: "snapmakerU1"))
        XCTAssertEqual(BambuModel.model(forSerial: "03900a000000001"), BambuModel.a1)
        XCTAssertEqual(BambuModel.model(forSerial: " 01P00A000000001"), BambuModel.p1s)
        XCTAssertNil(BambuModel.model(forSerial: "00M00A000000001"))
    }

    func testOnlyTheA1HasNoLight() {
        let a1 = PrinterConnection(name: "A1", host: "127.0.0.1", apiKey: "1", model: "bambuA1", kind: .bambuLAN, serial: "039")
        let p1s = PrinterConnection(name: "P1S", host: "127.0.0.1", apiKey: "1", model: "bambuP1S", kind: .bambuLAN, serial: "01P")
        #if canImport(Network)
        XCTAssertFalse(BambuLANClient(connection: a1).hasLight)
        XCTAssertTrue(BambuLANClient(connection: p1s).hasLight)
        #endif
    }
}
