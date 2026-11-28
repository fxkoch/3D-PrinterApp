import Foundation

/// Bambu Lab models the app knows. The keys are the `PrinterConnection.model` values (`PrinterModel` raw values).
public enum BambuModel {
    public static let p1s = "bambuP1S"
    public static let a1 = "bambuA1"

    /// The model ID the printer checks in `slice_info.config` ("printer_model_id").
    public static let modelIDs: [String: String] = [p1s: "C12", a1: "N2S"]

    /// Model ID for the name in a G-code header ("; printer_model = Bambu Lab A1"); nil for printers the app does not
    /// support (the A1 mini, X1 … keep the ID of the printer the file is sent to).
    public static func modelID(forName name: String) -> String? {
        switch name.lowercased() {
        case "bambu lab p1s": return modelIDs[p1s]
        case "bambu lab a1": return modelIDs[a1]
        default: return nil
        }
    }

    public static func modelID(for model: String) -> String? { modelIDs[model] }

    /// The model a serial number belongs to – the first three characters name it (01P… P1S, 039… A1). Only a hint
    /// for the setup form; nil when unknown.
    public static func model(forSerial serial: String) -> String? {
        let s = serial.trimmingCharacters(in: .whitespaces).uppercased()
        if s.hasPrefix("01P") { return p1s }
        if s.hasPrefix("039") { return a1 }
        return nil
    }
}
