package de.makerslice.app.printer

import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import okhttp3.Request
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Test

/**
 * The Android drivers against the virtual printers in tools/virtualprinters – never against real printers.
 *   U1_SIM=1        u1_multiace_sim.py on :17125
 *   KOBRA_HOST=…    kobra_s1_sim.py (handshake :18910, MQTT :9883)
 *   BAMBU_SIM=1     bambu_p1s_sim.py (MQTT :18883, FTPS :18990, state :18884)
 *   BAMBU_A1_SIM=1  bambu_p1s_sim.py --model a1 (MQTT :28883, FTPS :28990, state :28884)
 */
class VirtualPrinterTest {
    private fun env(key: String) = System.getenv(key)

    private suspend fun simState(port: Int): JSONObject =
        JSONObject(String(Http.execute(Request.Builder().url("http://127.0.0.1:$port/sim/state").build()).second))

    private suspend fun waitFor(d: PrinterDriver, state: PrinterStatus.JobState, seconds: Int = 15): PrinterStatus {
        var s = d.status()
        repeat(seconds * 3) {
            if (s.state == state) return s
            delay(330)
            s = d.status()
        }
        return s
    }

    private fun gcode(model: String) = """
        ; HEADER_BLOCK_START
        ; printer_model = $model
        ; HEADER_BLOCK_END
        ; filament_type = PLA
        ; filament used [g] = 1.5
        M140 S60
        M104 S220
        ;LAYER_CHANGE
        G1 X10 Y10 Z0.2 E1 F1200
        ;LAYER_CHANGE
        G1 X20 Y10 Z0.4 E1 F1200
    """.trimIndent().toByteArray()

    @Test fun u1StatusAndCommands() = runBlocking {
        assumeTrue("U1_SIM not set", env("U1_SIM") != null)
        val d = MoonrakerClient(PrinterConnection(name = "U1", host = "127.0.0.1:17125"))
        val s = d.status()
        assertTrue(s.tools.isNotEmpty())
        assertTrue("multiACE reported", s.ace != null)
        d.setBedTemperature(0)
        val scripts = simState(17125).getJSONArray("scripts").values().map { it.toString() }
        assertTrue(scripts.any { it.contains("M140 S0") })
    }

    @Test fun kobraHandshakeUploadAndControl() = runBlocking {
        val host = env("KOBRA_HOST")
        assumeTrue("KOBRA_HOST not set", host != null)
        val d = AnycubicLanClient(PrinterConnection(name = "Kobra", host = host!!, model = "kobraS1", kind = ConnectionKind.AnycubicLAN))
        try {
            var s = d.status()
            assertTrue(s.firmware != null || s.tools.isNotEmpty())
            if (s.isActive) { d.cancel(); s = waitFor(d, PrinterStatus.JobState.Cancelled) }
            d.setLight(false)
            d.upload(gcode("Anycubic Kobra S1"), "android-test.gcode", startPrint = true)
            s = waitFor(d, PrinterStatus.JobState.Printing)
            assertEquals(PrinterStatus.JobState.Printing, s.state)
            d.pause()
            assertEquals(PrinterStatus.JobState.Paused, waitFor(d, PrinterStatus.JobState.Paused).state)
            d.resume()
            assertEquals(PrinterStatus.JobState.Printing, waitFor(d, PrinterStatus.JobState.Printing).state)
            d.cancel()
            assertFalse(d.status().isActive)
        } finally {
            d.disconnect()
        }
    }

    @Test fun p1sUploadStartPauseResumeCancel() = runBlocking {
        assumeTrue("BAMBU_SIM not set", env("BAMBU_SIM") != null)
        val d = BambuLanClient(PrinterConnection(name = "P1S", host = "127.0.0.1", apiKey = "12345678", model = "bambuP1S",
            kind = ConnectionKind.BambuLAN, serial = "01P00A000000001")).apply { mqttPort = 18883; ftpsPort = 18990 }
        try {
            var s = d.status()
            assertEquals(4, s.filaments.size)
            assertEquals(31.0, s.filamentBox?.humidity)
            assertTrue(d.hasLight)
            if (s.isActive) { d.cancel(); waitFor(d, PrinterStatus.JobState.Cancelled) }
            d.upload(gcode("Bambu Lab P1S"), "Würfel.gcode", startPrint = true)
            val upload = simState(18884).getJSONObject("uploads").let { it.getJSONObject(it.keys().asSequence().last()) }
            assertEquals(true, upload.optBoolean("valid"))
            assertEquals("C12", upload.optString("printer_model_id"))
            s = waitFor(d, PrinterStatus.JobState.Printing)
            assertEquals(PrinterStatus.JobState.Printing, s.state)
            d.pause()
            assertEquals(PrinterStatus.JobState.Paused, waitFor(d, PrinterStatus.JobState.Paused).state)
            d.resume()
            assertEquals(PrinterStatus.JobState.Printing, waitFor(d, PrinterStatus.JobState.Printing).state)
            d.setSpeedMode(1)
            d.setLight(false)
            d.cancel()
            assertEquals(PrinterStatus.JobState.Cancelled, waitFor(d, PrinterStatus.JobState.Cancelled).state)
        } finally {
            d.disconnect()
        }
    }

    @Test fun wrongAccessCodeIsExplained() = runBlocking {
        assumeTrue("BAMBU_SIM not set", env("BAMBU_SIM") != null)
        val d = BambuLanClient(PrinterConnection(name = "P1S", host = "127.0.0.1", apiKey = "00000000", model = "bambuP1S",
            kind = ConnectionKind.BambuLAN, serial = "01P00A000000001")).apply { mqttPort = 18883; ftpsPort = 18990 }
        try {
            d.status()
            fail("must be rejected")
        } catch (e: PrinterException) {
            assertTrue(e.message, e.message!!.contains("Zugangscode"))
        } finally {
            d.disconnect()
        }
    }

    @Test fun a1AcceptsItsOwnFilesOnly() = runBlocking {
        assumeTrue("BAMBU_A1_SIM not set", env("BAMBU_A1_SIM") != null)
        val d = BambuLanClient(PrinterConnection(name = "A1", host = "127.0.0.1", apiKey = "12345678", model = "bambuA1",
            kind = ConnectionKind.BambuLAN, serial = "03900A000000001")).apply { mqttPort = 28883; ftpsPort = 28990 }
        try {
            val s = d.status()
            assertNull("no chamber light", s.lightOn)
            assertNull("AMS lite has no humidity sensor", s.filamentBox?.humidity)
            assertNull("the A1 has no chamber sensor", s.chamber)
            assertFalse(d.hasLight)
            try {
                d.upload(gcode("Bambu Lab P1S"), "p1s.gcode", startPrint = false)
                fail("a P1S file must not go to the A1")
            } catch (e: UnsupportedException) {
                assertTrue(e.message, e.message!!.contains("nicht für den Bambu Lab A1"))
            }
            d.upload(gcode("Bambu Lab A1"), "a1.gcode", startPrint = false)
            val uploads = simState(28884).getJSONObject("uploads")
            val upload = uploads.getJSONObject(uploads.keys().asSequence().last { it.startsWith("a1") })
            assertEquals(true, upload.optBoolean("valid"))
            assertEquals("N2S", upload.optString("printer_model_id"))
        } finally {
            d.disconnect()
        }
    }
}
