package de.makerslice.app.printer

import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Test

/** Checks added for 1.0 (review findings): foreign files, 3MF plates, authorization flags, camera, silent printers. */
class ReleaseChecksTest {
    private fun gcode(model: String?) = ((model?.let { "; printer_model = $it\n" } ?: "") + "G28\nG1 X10\n").toByteArray()

    @Test fun foreignPrintFilesAreRefused() {
        PrintFileCheck.check(gcode("Snapmaker U1"), "a.gcode", PrinterModel.SnapmakerU1)
        PrintFileCheck.check(gcode("Anycubic Kobra S1"), "a.gcode", PrinterModel.KobraS1)
        PrintFileCheck.check(gcode("Bambu Lab A1"), "a.gcode", PrinterModel.BambuA1)
        PrintFileCheck.check(gcode(null), "a.gcode", PrinterModel.BambuA1)   // no header: cannot tell, is sent
        // Custom printer profiles write the key without a name: cannot tell either, is sent.
        PrintFileCheck.check("; printer_model = \nG28\n".toByteArray(), "a.gcode", PrinterModel.SnapmakerU1)
        assertNull(BambuPackage.info("; printer_model = \nG28\n".toByteArray()).printerModel)
        assertEquals(BambuCamera("h", "1", 6000), BambuCamera("h", "1", 6000))   // same camera: no reconnect on recomposition
        for ((model, target) in listOf("Original Prusa MK4" to PrinterModel.BambuA1, "Bambu Lab P1S" to PrinterModel.SnapmakerU1,
                "Bambu Lab A1 mini" to PrinterModel.BambuA1, "Snapmaker U1" to PrinterModel.KobraS1)) {
            try {
                PrintFileCheck.check(gcode(model), "a.gcode", target)
                fail("$model must not go to $target")
            } catch (e: UnsupportedException) {
                assertTrue(e.message!!.contains(model))
            }
        }
        // A Bambu 3MF is not G-code for Klipper or the Kobra.
        val zip = BambuPackage.make(gcode("Bambu Lab P1S"), "x")
        try {
            PrintFileCheck.check(zip, "x.gcode.3mf", PrinterModel.SnapmakerU1)
            fail("3MF to the U1")
        } catch (e: UnsupportedException) {
            assertTrue(e.message!!.contains("3MF"))
        }
    }

    @Test fun slicedBambuPlateIsRead() {
        val g = "; printer_model = Bambu Lab A1\n; filament_type = PLA;PETG\n; filament used [g] = 1.0, 2.0\nG28\n".toByteArray()
        val plate = BambuPackage.read3mf(BambuPackage.make(g, "x"))!!
        assertEquals("N2S", plate.modelId)
        assertEquals(2, plate.filaments)
        assertEquals(BambuPackage.md5Upper(g), plate.md5)
        val p1s = PrinterConnection(name = "P1S", host = "h", model = "bambuP1S", kind = ConnectionKind.BambuLAN)
        try {
            PrintFileCheck.checkBambuModelId("N2S", p1s)
            fail("an A1 plate must not go to the P1S")
        } catch (e: UnsupportedException) {
            assertTrue(e.message!!.contains("Bambu Lab A1"))
        }
        PrintFileCheck.checkBambuModelId("C12", p1s)
        PrintFileCheck.checkBambuModelId(null, p1s)
        assertNull(BambuPackage.read3mf(BambuPackage.zip(listOf("a.txt" to ByteArray(1)))))
    }

    @Test fun authorizationFlags() {
        assertEquals(true, PrinterStatus().applyBambu(JSONObject("""{"fun":"3EC1AFFF9CFF"}""")).needsAuthorization)
        assertEquals(false, PrinterStatus().applyBambu(JSONObject("""{"fun":"3EC18FFF9CFF"}""")).needsAuthorization)
        assertEquals(true, PrinterStatus().applyBambu(JSONObject("""{"flag3":16}""")).needsAuthorization)
        assertNull(PrinterStatus().applyBambu(JSONObject("""{"gcode_state":"IDLE"}""")).needsAuthorization)
        val auth = BambuCamera("h", "12345678").authPacket()
        assertEquals(80, auth.size)
        assertEquals(0x40, auth[0].toInt())
        assertEquals(0x30, auth[5].toInt())
        assertEquals("bblp", String(auth, 16, 4))
        assertEquals("12345678", String(auth, 48, 8))
        assertEquals("Zeitüberschreitung – ist der Drucker eingeschaltet?", networkReason(java.net.SocketTimeoutException("Read timed out")))
    }

    private fun p1s(serial: String = "01P00A000000001") = BambuLanClient(PrinterConnection(name = "P1S", host = "127.0.0.1", apiKey = "12345678",
        model = "bambuP1S", kind = ConnectionKind.BambuLAN, serial = serial)).apply { mqttPort = 18883; ftpsPort = 18990; cameraPort = 18600 }

    /** bambu_p1s_sim.py --camera-port 18600 (BAMBU_SIM=1). */
    @Test fun p1sCameraAndWrongSerial() = runBlocking {
        assumeTrue("BAMBU_SIM not set", System.getenv("BAMBU_SIM") != null)
        val d = p1s()
        try {
            val jpeg = withTimeout(10_000) { d.camera!!.frames().first() }
            assertEquals(0xFF.toByte(), jpeg[0])
            assertEquals(0xD8.toByte(), jpeg[1])
            assertFalse(d.status().needsAuthorization ?: false)
        } finally {
            d.disconnect()
        }
        val wrong = p1s("01P00A00000000X")
        try {
            wrong.status()
            fail("a wrong serial number must not look connected")
        } catch (e: PrinterException) {
            assertTrue(e.message, e.message!!.contains("Seriennummer"))
        } finally {
            wrong.disconnect()
        }
    }

    /** bambu_p1s_sim.py --model a1 --cloud --authorization (BAMBU_A1_SIM=1): current firmware without developer mode. */
    @Test fun a1WithAuthorizationExplainsWhyCommandsDoNothing() = runBlocking {
        assumeTrue("BAMBU_A1_SIM not set", System.getenv("BAMBU_A1_SIM") != null)
        val d = BambuLanClient(PrinterConnection(name = "A1", host = "127.0.0.1", apiKey = "12345678", model = "bambuA1",
            kind = ConnectionKind.BambuLAN, serial = "03900A000000001")).apply { mqttPort = 28883; ftpsPort = 28990 }
        try {
            assertEquals(true, d.status().needsAuthorization)
            try {
                d.pause()
                fail("ignored by the printer")
            } catch (e: PrinterException) {
                assertTrue(e.message, e.message!!.contains("Entwicklermodus"))
            }
        } finally {
            d.disconnect()
        }
    }
}
