package de.makerslice.app.printer

import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Test

class BambuCloudTest {
    @After fun reset() { BambuCloud.testEndpoint = null }

    @Test fun loginAnswers() {
        assertEquals(BambuCloud.LoginStep.Done("abc", 7776000), BambuCloud.loginStep(JSONObject("""{"accessToken":"abc","expiresIn":7776000,"loginType":""}""")))
        assertEquals(BambuCloud.LoginStep.NeedsEmailCode, BambuCloud.loginStep(JSONObject("""{"accessToken":"","loginType":"verifyCode"}""")))
        assertEquals(BambuCloud.LoginStep.NeedsTfa("k1"), BambuCloud.loginStep(JSONObject("""{"loginType":"tfa","tfaKey":"k1"}""")))
        try {
            BambuCloud.loginStep(JSONObject("{}"))
            fail("no token, no next step")
        } catch (_: PrinterException) { }
    }

    @Test fun devicesOfTheAccount() {
        val list = BambuCloud.parseDevices(JSONObject("""{"devices":[
            {"dev_id":"03900A1","name":"A1 bei Freunden","online":true,"print_status":"RUNNING","dev_model_name":"N2S","dev_product_name":"A1","dev_access_code":"87654321"},
            {"dev_id":"0300AB","name":"Mini","online":false,"dev_model_name":"N1","dev_product_name":"A1 mini"},
            {"name":"ohne Seriennummer"}]}"""))
        assertEquals(2, list.size)
        assertEquals(PrinterModel.BambuA1, list[0].model)
        assertEquals("87654321", list[0].accessCode)
        assertNull("A1 mini is not supported yet", list[1].model)
        assertFalse(list[1].online)
        val account = BambuCloud.Account("a@b.c", BambuCloud.Region.Global, "tok", "42", System.currentTimeMillis() + 1000)
        assertEquals(BambuCloud.Broker("us.mqtt.bambulab.com", 8883, "u_42", "tok", true), BambuCloud.broker(account))
        assertEquals(account, BambuCloud.Account.fromJson(account.toJson()))
        assertEquals("cn.mqtt.bambulab.com", BambuCloud.broker(account.copy(region = BambuCloud.Region.China)).host)
    }

    /** bambu_p1s_sim.py --model a1 --cloud … (BAMBU_CLOUD_SIM=1): login, printers of the account, status over the cloud. */
    @Test fun cloudLoginAndStatus() = runBlocking {
        assumeTrue("BAMBU_CLOUD_SIM not set", System.getenv("BAMBU_CLOUD_SIM") != null)
        BambuCloud.testEndpoint = BambuCloud.TestEndpoint("http://127.0.0.1:28884", "127.0.0.1", 28883)
        try {
            BambuCloud.login("test@makerslice.invalid", "falsch", BambuCloud.Region.Global)
            fail("wrong password")
        } catch (e: RejectedException) {
            assertEquals("E-Mail oder Passwort falsch.", e.message)
        }
        val done = BambuCloud.login("test@makerslice.invalid", "geheim", BambuCloud.Region.Global) as BambuCloud.LoginStep.Done
        val account = BambuCloud.account("test@makerslice.invalid", BambuCloud.Region.Global, done)
        assertEquals("1234567", account.uid)
        assertFalse(account.expired)
        // Accounts without password: a code by e-mail.
        assertEquals(BambuCloud.LoginStep.NeedsEmailCode, BambuCloud.login("code@makerslice.invalid", "", BambuCloud.Region.Global))
        BambuCloud.sendEmailCode("code@makerslice.invalid", BambuCloud.Region.Global)
        assertTrue(BambuCloud.loginWithEmailCode("code@makerslice.invalid", "123456", BambuCloud.Region.Global) is BambuCloud.LoginStep.Done)

        val device = BambuCloud.devices(account).single()
        assertEquals(PrinterModel.BambuA1, device.model)
        val p = PrinterConnection(name = device.name, host = "", apiKey = device.accessCode, model = device.model!!.raw,
            kind = ConnectionKind.BambuLAN, serial = device.serial)
        val d = BambuLanClient(p, BambuCloud.broker(account))
        try {
            assertTrue(d.readOnly)
            val s = d.status()
            assertTrue(s.filaments.isNotEmpty())
            assertEquals("01.08.02.00", s.firmware)
            // Like current firmware: control commands from the cloud are ignored – the app explains why.
            try {
                d.pause()
                fail("ignored by the printer")
            } catch (e: PrinterException) {
                assertTrue(e.message, e.message!!.contains("Entwicklermodus"))
            }
            try {
                d.upload("G28\n".toByteArray(), "x.gcode", startPrint = true)
                fail("no upload over the cloud")
            } catch (e: UnsupportedException) {
                assertTrue(e.message!!.contains("Bambu Cloud"))
            }
        } finally {
            d.disconnect()
        }
    }
}
