package de.makerslice.app

import androidx.test.ext.junit.runners.AndroidJUnit4
import de.makerslice.app.printer.BambuLanClient
import de.makerslice.app.printer.ConnectionKind
import de.makerslice.app.printer.Http
import de.makerslice.app.printer.PrinterConnection
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.Request
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith

/**
 * The Bambu LAN path on Android itself (TLS by Conscrypt, not the JVM): FTPS upload with session reuse and the
 * chamber camera, against bambu_p1s_sim.py --bind 0.0.0.0 --camera-port 18600 on the Mac (10.0.2.2).
 */
@RunWith(AndroidJUnit4::class)
class BambuOnDeviceTest {
    @Test fun uploadAndCameraOverAndroidTls() = runBlocking {
        val d = BambuLanClient(PrinterConnection(name = "P1S", host = "10.0.2.2", apiKey = "12345678", model = "bambuP1S",
            kind = ConnectionKind.BambuLAN, serial = "01P00A000000001")).apply { mqttPort = 18883; ftpsPort = 18990; cameraPort = 18600 }
        try {
            d.status()
            val gcode = "; printer_model = Bambu Lab P1S\n; filament_type = PLA\nG28\nG1 X10 Y10 Z0.2 E1\n".toByteArray()
            d.upload(gcode, "android-conscrypt.gcode", startPrint = false)
            val state = JSONObject(String(Http.execute(Request.Builder().url("http://10.0.2.2:18884/sim/state").build()).second))
            val uploads = state.getJSONObject("uploads")
            val upload = uploads.getJSONObject(uploads.keys().asSequence().last { it.startsWith("android-conscrypt") })
            assertEquals("the printer got the complete file", true, upload.optBoolean("valid"))
            val jpeg = withTimeout(15_000) { d.camera!!.frames().first() }
            assertEquals(0xFF.toByte(), jpeg[0])
        } finally {
            d.disconnect()
        }
    }
}
