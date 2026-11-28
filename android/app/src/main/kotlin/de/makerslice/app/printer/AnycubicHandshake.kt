package de.makerslice.app.printer

import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * LAN-mode handshake of Anycubic printers (Kobra S1), as documented by the community projects anycubic-lan and
 * anycubic_ha_local: GET :18910/info → signed POST to ctrlInfoUrl → AES-decrypt the MQTT credentials.
 */
object AnycubicHandshake {
    const val DISCOVERY_PORT = 18910
    const val TOPIC_PREFIX = "anycubic/anycubicCloud/v1"

    data class Discovery(val token: String, val ctrlInfoUrl: String, val modelId: Int, val modelName: String?, val serial: String?)
    data class Credentials(val host: String, val port: Int, val username: String, val password: String, val deviceId: String,
                           val modelId: Int, val modelName: String?)

    class LanModeOff : PrinterException("Der LAN-Modus ist am Drucker ausgeschaltet. Einstellungen → Netzwerk → LAN-Modus einschalten.")

    fun md5Hex(text: String): String = md5Hex(text.toByteArray(Charsets.UTF_8))
    fun md5Hex(bytes: ByteArray): String = MessageDigest.getInstance("MD5").digest(bytes).joinToString("") { "%02x".format(it) }

    fun parseDiscovery(json: JSONObject): Discovery {
        if (json.strOrNull("ctrlType") == "cloud") throw LanModeOff()
        val token = json.strOrNull("token")?.takeIf { it.length == 32 } ?: throw PrinterException("Drucker wird nicht unterstützt: Token fehlt")
        val ctrl = json.strOrNull("ctrlInfoUrl")?.takeIf { it.isNotEmpty() } ?: throw PrinterException("Drucker wird nicht unterstützt: Steuer-URL fehlt")
        val model = json.num("modelId")?.toInt() ?: throw PrinterException("Drucker wird nicht unterstützt: modelId fehlt")
        return Discovery(token, ctrl, model, json.strOrNull("modelName"), json.strOrNull("cn"))
    }

    /** `md5_hex(md5_hex(token[:16]) + ts + nonce)`. */
    fun signature(token: String, ts: Long, nonce: String) = md5Hex(md5Hex(token.take(16)) + ts + nonce)

    fun controlUrl(d: Discovery, ts: Long, nonce: String, did: String): String {
        val sep = if (d.ctrlInfoUrl.contains("?")) "&" else "?"
        return "${d.ctrlInfoUrl}${sep}ts=$ts&nonce=$nonce&sign=${signature(d.token, ts, nonce)}&did=$did"
    }

    fun parseControlResponse(json: JSONObject, d: Discovery): Credentials {
        val code = json.num("code")?.toInt()
        if (code != 200) throw PrinterException("Der Drucker hat die Verbindung abgelehnt: ${json.strOrNull("message") ?: "Code ${code ?: -1}"}")
        val data = json.optJSONObject("data") ?: throw PrinterException("Unerwartete Antwort vom Drucker: Zugangsdaten fehlen")
        val info = data.strOrNull("info") ?: throw PrinterException("Unerwartete Antwort vom Drucker: Zugangsdaten fehlen")
        val ivSource = data.strOrNull("token") ?: throw PrinterException("Unerwartete Antwort vom Drucker: Zugangsdaten fehlen")
        val key = d.token.toByteArray(Charsets.UTF_8).copyOfRange(16, 32)
        val iv = ivSource.toByteArray(Charsets.UTF_8).copyOf(16)
        val plain = try {
            val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), IvParameterSpec(iv))
            cipher.doFinal(Base64.getDecoder().decode(info))
        } catch (e: Exception) {
            throw PrinterException("Unerwartete Antwort vom Drucker: Entschlüsselung fehlgeschlagen")
        }
        val creds = parseObject(plain) ?: throw PrinterException("Unerwartete Antwort vom Drucker: Zugangsdaten unvollständig")
        val broker = creds.strOrNull("broker")
        val user = creds.strOrNull("username")
        val pass = creds.strOrNull("password")
        val device = creds.strOrNull("deviceId")
        if (broker == null || user == null || pass == null || device == null || device.any { it in "/#+" }) {
            throw PrinterException("Unerwartete Antwort vom Drucker: Zugangsdaten unvollständig")
        }
        val uri = runCatching { java.net.URI(broker) }.getOrNull()
        val host = uri?.host ?: throw PrinterException("Unerwartete Antwort vom Drucker: Broker-Adresse ungültig")
        return Credentials(host, if (uri.port > 0) uri.port else 9883, user, pass, device, d.modelId, d.modelName)
    }

    /** Runs the full handshake against [host]. */
    suspend fun perform(host: String): Credentials {
        val (code, infoBody) = Http.execute(Request.Builder().url("http://$host:$DISCOVERY_PORT/info").build())
        if (code != 200) throw PrinterException("Unerwartete Antwort vom Drucker: HTTP $code")
        val discovery = parseDiscovery(parseObject(infoBody) ?: throw PrinterException("Unerwartete Antwort vom Drucker: Info ist kein JSON"))
        val ts = System.currentTimeMillis()
        val alnum = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        val nonce = (1..6).map { alnum.random() }.joinToString("")
        val did = (1..32).map { "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789".random() }.joinToString("")
        val url = controlUrl(discovery, ts, nonce, did)
        if (!url.startsWith("http://") && !url.startsWith("https://")) throw PrinterException("Unerwartete Antwort vom Drucker: Steuer-URL ungültig")
        val (ctrlCode, ctrlBody) = Http.execute(Request.Builder().url(url).post(ByteArray(0).toRequestBody()).build())
        if (ctrlCode != 200) throw PrinterException("Unerwartete Antwort vom Drucker: HTTP $ctrlCode")
        return parseControlResponse(parseObject(ctrlBody) ?: throw PrinterException("Unerwartete Antwort vom Drucker: Antwort ist kein JSON"), discovery)
    }

    /** MQTT payload "data" that starts an uploaded file (no slot mapping: the printer uses its own assignment). */
    fun startData(fileName: String, md5: String, size: Int): JSONObject = JSONObject().apply {
        put("taskid", "-1"); put("url", ""); put("filename", fileName); put("md5", md5); put("filepath", JSONObject.NULL)
        put("filetype", 1); put("project_type", 1); put("filesize", size)
        put("task_settings", JSONObject().apply {
            put("auto_leveling", 1); put("vibration_compensation", 0); put("flow_calibration", 0); put("dry_mode", 0)
            put("ai_settings", JSONObject().put("status", 0).put("count", 0).put("type", 0))
            put("timelapse", JSONObject().put("status", 0).put("count", 0).put("type", 0))
            put("drying_settings", JSONObject().put("status", 0).put("target_temp", 0).put("duration", 0).put("remain_time", 0))
            put("model_objects_skip_parts", JSONArray())
        })
    }
}
