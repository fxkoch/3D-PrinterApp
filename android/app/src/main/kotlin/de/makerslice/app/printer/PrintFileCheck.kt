package de.makerslice.app.printer

/**
 * Refuses print files made for another printer before they are sent: a foreign start sequence can drive the nozzle
 * into the bed (Bambu) or run into "Move out of range" after heating up (Klipper). Slicers name the printer in the
 * G-code ("; printer_model = …"); files without that line cannot be checked and are sent.
 */
object PrintFileCheck {
    private fun isZip(d: ByteArray) = d.size > 3 && d[0] == 'P'.code.toByte() && d[1] == 'K'.code.toByte()

    fun check(data: ByteArray, fileName: String, target: PrinterModel) {
        if (isZip(data) || fileName.lowercase().endsWith(".3mf")) {
            if (!target.isBambu) throw UnsupportedException("„$fileName“ ist ein 3MF-Projekt, kein G-Code. Bitte im Slicer für den ${target.displayName} slicen und als G-Code exportieren.")
            return
        }
        // Custom printer profiles write "; printer_model = " without a name: then there is nothing to check.
        val model = BambuPackage.info(data).printerModel?.takeIf { it.isNotBlank() } ?: return
        if (!matches(model, target)) {
            throw UnsupportedException("Die Datei wurde für „$model“ gesliced, nicht für den ${target.displayName}. Bitte für diesen Drucker neu slicen – sonst stimmen Startablauf und Bauraum nicht.")
        }
    }

    /** Whether the printer named in a G-code header is [target]. */
    fun matches(model: String, target: PrinterModel): Boolean {
        val m = model.lowercase()
        return when (target) {
            PrinterModel.SnapmakerU1 -> m.contains("snapmaker") && Regex("""\bu1\b""").containsMatchIn(m)
            PrinterModel.KobraS1 -> m.contains("kobra s1")
            PrinterModel.BambuP1S -> m.contains("bambu") && m.contains("p1s")
            PrinterModel.BambuA1 -> m.contains("bambu") && Regex("""\ba1\b(?!\s*mini)""").containsMatchIn(m)
        }
    }

    /** A sliced Bambu 3MF names its model by ID (C12 P1S, N2S A1, N1 A1 mini …). */
    fun checkBambuModelId(id: String?, connection: PrinterConnection) {
        val own = BambuModel.modelIds[connection.model] ?: return
        if (id == null || id == own) return
        val name = BambuModel.modelIds.entries.firstOrNull { it.value == id }?.key?.let { PrinterModel.from(it).displayName } ?: "Modell-ID $id"
        throw UnsupportedException("Die 3MF-Datei ist für „$name“ gesliced, nicht für den ${connection.printerModel.displayName}. Bitte in Bambu Studio für diesen Drucker neu slicen.")
    }
}
