package de.makerslice.app.printer

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.util.Base64
import java.util.zip.ZipInputStream
import javax.crypto.Cipher
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec

class ProtocolTest {
    @Test fun mqttPacketsRoundTrip() {
        val payload = """{"a":1}""".toByteArray()
        val bytes = MqttCodec.publish("device/X/report", payload)
        val p = MqttCodec.read(ByteArrayInputStream(bytes)) as MqttCodec.Packet.Publish
        assertEquals("device/X/report", p.topic)
        assertEquals(String(payload), String(p.payload))
        // Long packets use several length bytes.
        val big = ByteArray(20_000) { 'x'.code.toByte() }
        val q = MqttCodec.read(ByteArrayInputStream(MqttCodec.publish("t", big))) as MqttCodec.Packet.Publish
        assertEquals(20_000, q.payload.size)
        assertEquals(MqttCodec.Packet.ConnAck(5), MqttCodec.parse(0x20, byteArrayOf(0, 5)))
    }

    @Test fun anycubicHandshakeDecryptsTheCredentials() {
        val token = "0123456789abcdefFEDCBA9876543210"
        val d = AnycubicHandshake.parseDiscovery(JSONObject("""{"token":"$token","ctrlInfoUrl":"http://1.2.3.4:18910/ctrl","modelId":"20025","modelName":"Anycubic Kobra S1"}"""))
        assertEquals(20025, d.modelId)
        assertEquals(AnycubicHandshake.md5Hex(AnycubicHandshake.md5Hex("0123456789abcdef") + "1700000000000" + "abc123"),
            AnycubicHandshake.signature(token, 1700000000000, "abc123"))
        val creds = """{"broker":"mqtts://192.168.1.9:9883","username":"u","password":"p","deviceId":"dev1"}"""
        val iv = "ivtoken".toByteArray().copyOf(16)
        val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding").apply {
            init(Cipher.ENCRYPT_MODE, SecretKeySpec(token.substring(16).toByteArray(), "AES"), IvParameterSpec(iv))
        }
        val info = Base64.getEncoder().encodeToString(cipher.doFinal(creds.toByteArray()))
        val c = AnycubicHandshake.parseControlResponse(JSONObject("""{"code":200,"data":{"info":"$info","token":"ivtoken"}}"""), d)
        assertEquals("192.168.1.9", c.host)
        assertEquals(9883, c.port)
        assertEquals("dev1", c.deviceId)
        try {
            AnycubicHandshake.parseDiscovery(JSONObject("""{"ctrlType":"cloud"}"""))
            throw AssertionError("LAN mode off must be reported")
        } catch (e: AnycubicHandshake.LanModeOff) { }
    }

    @Test fun moonrakerStatusIsParsed() {
        val s = PrinterStatus.fromMoonraker(JSONObject("""{
            "print_stats":{"state":"printing","filename":"cube.gcode","print_duration":600,"info":{"current_layer":12,"total_layer":100}},
            "display_status":{"progress":0.25},
            "heater_bed":{"temperature":59.8,"target":60},
            "extruder":{"temperature":219,"target":220},"extruder1":{"temperature":140,"target":0},
            "toolhead":{"extruder":"extruder1"},"gcode_move":{"speed_factor":1.25},
            "print_task_config":{"filament_exist":[true,false],"filament_type":["PLA","PETG"],"filament_color_rgba":["FF0000FF","00FF00FF"]}
        }"""))
        assertEquals(PrinterStatus.JobState.Printing, s.state)
        assertEquals(0.25, s.progress, 1e-9)
        assertEquals(1800.0, s.remainingSeconds!!, 1e-6)
        assertEquals(2, s.tools.size)
        assertEquals(1, s.activeTool)
        assertEquals(125.0, s.speedPercent)
        assertEquals("#FF0000", s.filaments[0].color)
        assertFalse(s.filaments[1].present)
        assertEquals(12, s.currentLayer)
    }

    @Test fun anycubicReportsAreMerged() {
        var s = PrinterStatus()
        s = s.applyAnycubic("info", JSONObject("""{"state":"busy","temp":{"curr_nozzle_temp":200,"target_nozzle_temp":220,"curr_hotbed_temp":50,"target_hotbed_temp":60},
            "project":{"progress":40,"remain_time":30,"filename":"a.gcode","taskid":77,"state":"printing"},"urls":{"rtspUrl":"http://10.0.0.5:18088/flv"}}"""))
        assertEquals(PrinterStatus.JobState.Printing, s.state)
        assertEquals(0.4, s.progress, 1e-9)
        assertEquals(1800.0, s.reportedRemainingSeconds)
        assertEquals("77", s.taskId)
        assertEquals("http://10.0.0.5:18088/flv", s.cameraStreamUrl)
        s = s.applyAnycubic("multiColorBox", JSONObject("""{"multi_color_box":[{"temp":30,"humidity":42,"loaded_slot":1,"slots":[{"index":0,"type":"PLA","color":[255,0,0]},{"index":1,"type":""}]}]}"""))
        assertEquals(42.0, s.filamentBox?.humidity)
        assertEquals(1, s.filamentBox?.activeSlot)
        assertEquals("#FF0000", s.filaments[0].color)
        assertFalse(s.filaments[1].present)
        s = s.applyAnycubic("info", JSONObject("""{"state":"free","last_project":{"state":"finished","filename":"a.gcode"}}"""))
        assertEquals(PrinterStatus.JobState.Complete, s.state)
        assertTrue(s.isIdle)
    }

    @Test fun bambuReportsAreMerged() {
        var s = PrinterStatus().applyBambu(JSONObject("""{"gcode_state":"RUNNING","mc_percent":30,"mc_remaining_time":45,"nozzle_temper":219.5,"nozzle_target_temper":220,
            "bed_temper":55,"bed_target_temper":55,"spd_lvl":2,"lights_report":[{"node":"chamber_light","mode":"on"}],
            "ams":{"ams":[{"humidity":"4","tray":[{"tray_type":"PLA","tray_color":"F5F5F0FF","tray_uuid":"0000"},{"tray_type":""}]}],"tray_now":"0"}}"""))
        assertEquals(PrinterStatus.JobState.Printing, s.state)
        assertEquals(2700.0, s.remainingSeconds)
        assertEquals(true, s.lightOn)
        assertEquals(30.0, s.filamentBox?.humidity)
        assertEquals("#F5F5F0", s.filaments[0].color)
        assertNull(s.filaments[0].vendor)
        s = s.applyBambu(JSONObject("""{"gcode_state":"FAILED","print_error":50348044}"""))
        assertEquals(PrinterStatus.JobState.Cancelled, s.state)
        assertTrue(PrinterStatus.bambuErrorText(0x0300400C).contains("0300-400C"))
    }

    @Test fun bambuPackageCarriesTheModelOfTheFile() {
        val a1 = "; printer_model = Bambu Lab A1\nG1 X10\n".toByteArray()
        val pkg = BambuPackage.make(a1, "a")
        assertTrue(String(pkg).contains("""key="printer_model_id" value="N2S""""))
        assertTrue(String(BambuPackage.make("G28\n".toByteArray(), "x", "N2S")).contains("""value="N2S""""))
        assertTrue(String(BambuPackage.make("G28\n".toByteArray(), "x")).contains("""value="C12""""))
        // A real ZIP: Java reads it back, MD5 matches.
        val names = mutableListOf<String>()
        ZipInputStream(ByteArrayInputStream(pkg)).use { z -> while (true) { names += (z.nextEntry ?: break).name } }
        assertTrue("Metadata/plate_1.gcode" in names)
        assertEquals(BambuPackage.md5Upper(a1), BambuPackage.plateMd5(pkg))
        assertEquals(BambuModel.A1, BambuModel.modelForSerial("03900A000000001"))
        assertNull(BambuModel.modelIdForName("Bambu Lab A1 mini"))
        assertEquals(3723, BambuPackage.parseDuration("1h 2m 3s"))
    }

    @Test fun connectionAddressesAndStorage() {
        val c = PrinterConnection(name = "U1", host = "http://192.168.68.57:7125/", remoteHost = "100.1.2.3")
        assertEquals("192.168.68.57", c.hostOnly)
        assertEquals(7125, c.explicitPort)
        assertEquals("100.1.2.3", c.remote?.host)
        assertNull(c.copy(remoteHost = c.host).remote)
        val back = PrinterConnection.listFromJson(PrinterConnection.listToJson(listOf(c)))
        assertEquals(c, back.single())
        // The iPhone's JSON shape is read as is.
        val ios = PrinterConnection.listFromJson("""[{"id":"A","name":"P1S","host":"1.2.3.4","apiKey":"123","model":"bambuP1S","kind":"bambuLAN","serial":"01P"}]""").single()
        assertEquals(ConnectionKind.BambuLAN, ios.kind)
        assertEquals(PrinterModel.BambuP1S, ios.printerModel)
        assertEquals(PrinterModel.SnapmakerU1, PrinterConnection.fromJson(JSONObject("""{"name":"x","host":"h"}""")).printerModel)
    }

    @Test fun networkHosts() {
        val hosts = NetworkScanner.hosts("192.168.68.23", 22)
        assertEquals(1021, hosts.size)
        assertEquals("192.168.68.1", hosts.first())
        assertEquals("192.168.71.254", hosts.last())
        assertFalse("192.168.68.23" in hosts)
        assertEquals(253, NetworkScanner.hosts("10.0.0.5", 24).size)
        assertNotNull(BambuFtps.passivePort("227 Entering Passive Mode (192,168,1,5,195,80)"))
        assertEquals(50000, BambuFtps.passivePort("227 Entering Passive Mode (192,168,1,5,195,80)"))
        // Like on the iPhone: only ASCII letters, digits and "-_. " stay.
        assertEquals("W_rfel_.gcode", MoonrakerClient.sanitize("Würfel?"))
    }
}
