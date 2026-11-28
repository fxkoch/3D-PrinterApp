package de.makerslice.app.printer

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

/**
 * The Bambu Lab account (Bambu Cloud), as used by Bambu Handy and documented by the community (OpenBambuAPI,
 * ha-bambulab). It gives the printers of the account (serial number, model, access code) and their live status over the
 * cloud MQTT broker – from anywhere, without LAN mode or VPN.
 *
 * Current firmware (A1 from 01.05, P1S from 01.08.02) accepts no control commands from other apps over the cloud
 * ("authorization control"): over the cloud the app only shows the status.
 */
object BambuCloud {
    enum class Region(val raw: String, val label: String, val api: String, val web: String, val mqtt: String) {
        Global("global", "Weltweit (Europa, Amerika, Asien)", "https://api.bambulab.com", "https://bambulab.com", "us.mqtt.bambulab.com"),
        China("china", "China", "https://api.bambulab.cn", "https://bambulab.cn", "cn.mqtt.bambulab.com");

        companion object { fun from(raw: String?) = entries.firstOrNull { it.raw == raw } ?: Global }
    }

    /** Only for tests against the virtual printer (tools/virtualprinters/bambu_p1s_sim.py --cloud). */
    data class TestEndpoint(val api: String, val mqttHost: String, val mqttPort: Int)
    @Volatile var testEndpoint: TestEndpoint? = null

    data class Account(val email: String, val region: Region, val token: String, val uid: String, val expiresAt: Long) {
        val expired: Boolean get() = System.currentTimeMillis() > expiresAt

        fun toJson(): JSONObject = JSONObject().put("email", email).put("region", region.raw).put("token", token).put("uid", uid).put("expiresAt", expiresAt)

        companion object {
            fun fromJson(o: JSONObject) = Account(o.optString("email"), Region.from(o.strOrNull("region")), o.optString("token"), o.optString("uid"), o.optLong("expiresAt"))
        }
    }

    sealed class LoginStep {
        data class Done(val token: String, val expiresInSeconds: Long) : LoginStep()
        /** Bambu sends a code by e-mail (new device, or accounts without password: Google/Apple). */
        data object NeedsEmailCode : LoginStep()
        /** Two-factor authentication: code from the authenticator app. */
        data class NeedsTfa(val tfaKey: String) : LoginStep()
    }

    data class Device(
        val serial: String,
        val name: String,
        /** Bambu model ID: N2S A1, C12 P1S, N1 A1 mini, … */
        val modelId: String,
        val productName: String,
        val accessCode: String?,
        val online: Boolean,
        val printStatus: String?,
    ) {
        /** The app's model for this device; null for models it does not support (yet). */
        val model: PrinterModel?
            get() = when (modelId.uppercase()) {
                "N2S" -> PrinterModel.BambuA1
                "C12" -> PrinterModel.BambuP1S
                else -> null
            }
    }

    private val json = "application/json".toMediaType()
    private fun api(region: Region) = testEndpoint?.api ?: region.api

    private fun error(body: ByteArray, code: Int): String {
        val o = parseObject(body)
        val text = o?.strOrNull("error") ?: o?.strOrNull("message")
        return when {
            text?.contains("Incorrect account or password", true) == true -> "E-Mail oder Passwort falsch."
            text?.contains("verification code", true) == true || text?.contains("code is incorrect", true) == true -> "Der Code stimmt nicht oder ist abgelaufen."
            code == 401 -> "Die Anmeldung ist abgelaufen. Bitte neu anmelden."
            code == 403 -> "Bambu Lab hat die Anfrage abgelehnt (HTTP 403). Später noch einmal versuchen."
            text != null -> "Bambu Lab meldet: $text"
            else -> "Bambu Lab antwortet nicht wie erwartet (HTTP $code)."
        }
    }

    private suspend fun post(region: Region, path: String, body: JSONObject, base: String = api(region)): JSONObject {
        val request = Request.Builder().url(base + path).post(body.toString().toRequestBody(json)).build()
        val (code, bytes) = Http.execute(request)
        if (code !in 200..299) throw RejectedException(code, error(bytes, code))
        return parseObject(bytes) ?: JSONObject()
    }

    private suspend fun get(region: Region, path: String, token: String): JSONObject {
        val request = Request.Builder().url(api(region) + path).header("Authorization", "Bearer $token").get().build()
        val (code, bytes) = Http.execute(request)
        if (code !in 200..299) throw RejectedException(code, error(bytes, code))
        return parseObject(bytes) ?: throw PrinterException("Bambu Lab antwortet nicht wie erwartet.")
    }

    /** Interprets the answer of the login endpoint. */
    fun loginStep(o: JSONObject): LoginStep {
        o.strOrNull("accessToken")?.takeIf { it.isNotEmpty() }?.let { return LoginStep.Done(it, o.optLong("expiresIn", 7_776_000)) }
        return when (o.strOrNull("loginType")) {
            "verifyCode" -> LoginStep.NeedsEmailCode
            "tfa" -> LoginStep.NeedsTfa(o.strOrNull("tfaKey") ?: throw PrinterException("Bambu Lab verlangt einen Zwei-Faktor-Code, nennt aber keinen Schlüssel."))
            else -> throw PrinterException("Bambu Lab hat die Anmeldung nicht bestätigt.")
        }
    }

    suspend fun login(email: String, password: String, region: Region): LoginStep =
        loginStep(post(region, "/v1/user-service/user/login", JSONObject().put("account", email.trim()).put("password", password)))

    /** Asks Bambu to e-mail a login code. */
    suspend fun sendEmailCode(email: String, region: Region) {
        post(region, "/v1/user-service/user/sendemail/code", JSONObject().put("email", email.trim()).put("type", "codeLogin"))
    }

    suspend fun loginWithEmailCode(email: String, code: String, region: Region): LoginStep =
        loginStep(post(region, "/v1/user-service/user/login", JSONObject().put("account", email.trim()).put("code", code.trim())))

    /** Two-factor login: the token comes back as a cookie of Bambu's website. */
    suspend fun loginWithTfa(tfaKey: String, code: String, region: Region): LoginStep.Done {
        val base = testEndpoint?.api ?: region.web
        val request = Request.Builder().url("$base/api/sign-in/tfa")
            .post(JSONObject().put("tfaKey", tfaKey).put("tfaCode", code.trim()).toString().toRequestBody(json)).build()
        val token = suspendResponseCookie(request, "token")
        return LoginStep.Done(token, 7_776_000)
    }

    private suspend fun suspendResponseCookie(request: Request, name: String): String =
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            Http.client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) throw RejectedException(response.code, error(response.body.bytes(), response.code))
                response.headers("Set-Cookie").firstNotNullOfOrNull { c ->
                    c.split(";").first().split("=", limit = 2).takeIf { it.size == 2 && it[0].trim() == name }?.get(1)
                } ?: throw PrinterException("Bambu Lab hat den Zwei-Faktor-Code nicht angenommen.")
            }
        }

    /** The user id; the cloud MQTT broker expects "u_<uid>" as user name. */
    suspend fun userId(token: String, region: Region): String =
        get(region, "/v1/design-user-service/my/preference", token).opt("uid")?.toString()?.takeIf { it.isNotEmpty() && it != "null" }
            ?: throw PrinterException("Bambu Lab hat keine Benutzer-ID geliefert.")

    fun parseDevices(o: JSONObject): List<Device> = (o.optJSONArray("devices")?.objects() ?: emptyList()).mapNotNull { d ->
        val serial = d.strOrNull("dev_id") ?: return@mapNotNull null
        Device(serial, d.strOrNull("name") ?: serial, d.strOrNull("dev_model_name") ?: "", d.strOrNull("dev_product_name") ?: "",
            d.strOrNull("dev_access_code"), d.optBoolean("online", false), d.strOrNull("print_status"))
    }

    suspend fun devices(account: Account): List<Device> = parseDevices(get(account.region, "/v1/iot-service/api/user/bind", account.token))

    /** Completes a login: asks for the user id and builds the account to keep. */
    suspend fun account(email: String, region: Region, done: LoginStep.Done): Account =
        Account(email.trim(), region, done.token, userId(done.token, region), System.currentTimeMillis() + done.expiresInSeconds * 1000)

    /** MQTT connection data of the account. */
    data class Broker(val host: String, val port: Int, val username: String, val password: String, val verifyCertificate: Boolean)

    fun broker(account: Account): Broker = testEndpoint?.let { Broker(it.mqttHost, it.mqttPort, "u_${account.uid}", account.token, verifyCertificate = false) }
        ?: Broker(account.region.mqtt, 8883, "u_${account.uid}", account.token, verifyCertificate = true)
}
