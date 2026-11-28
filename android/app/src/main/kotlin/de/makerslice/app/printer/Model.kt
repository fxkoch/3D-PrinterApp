package de.makerslice.app.printer

import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

/** The printers the app supports (raw values as in the iPhone app's `PrinterModel`). */
enum class PrinterModel(val raw: String, val displayName: String, val shortName: String) {
    SnapmakerU1("snapmakerU1", "Snapmaker U1", "U1"),
    KobraS1("kobraS1", "Anycubic Kobra S1", "Kobra S1"),
    BambuP1S("bambuP1S", "Bambu Lab P1S", "P1S"),
    BambuA1("bambuA1", "Bambu Lab A1", "A1");

    val isBambu: Boolean get() = this == BambuP1S || this == BambuA1

    /** How the app talks to this model by default. */
    val defaultKind: ConnectionKind
        get() = when (this) {
            KobraS1 -> ConnectionKind.AnycubicLAN
            BambuP1S, BambuA1 -> ConnectionKind.BambuLAN
            SnapmakerU1 -> ConnectionKind.Moonraker
        }

    companion object {
        fun from(raw: String?): PrinterModel = entries.firstOrNull { it.raw == raw } ?: SnapmakerU1
    }
}

enum class ConnectionKind(val raw: String, val displayName: String) {
    /** Klipper/Moonraker HTTP API (Snapmaker U1, Kobra S1 with Rinkhals). */
    Moonraker("moonraker", "Moonraker (Klipper)"),
    /** Anycubic stock firmware in LAN mode (local MQTT + HTTP upload). */
    AnycubicLAN("anycubicLAN", "Anycubic LAN-Modus"),
    /** Bambu Lab LAN mode (MQTT over TLS + FTPS). */
    BambuLAN("bambuLAN", "Bambu LAN-Modus");

    companion object {
        fun from(raw: String?): ConnectionKind = entries.firstOrNull { it.raw == raw } ?: Moonraker
    }
}

/** A configured printer – stored in the same JSON shape as on the iPhone. */
data class PrinterConnection(
    val id: String = UUID.randomUUID().toString().uppercase(),
    val name: String,
    /** Host or IP, optionally with port ("192.168.1.50" or "u1.local:7125"). */
    val host: String,
    /** Moonraker API key, or the Bambu access code. */
    val apiKey: String? = null,
    val model: String = PrinterModel.SnapmakerU1.raw,
    val kind: ConnectionKind = ConnectionKind.Moonraker,
    /** Bambu serial number (the MQTT topics contain it). */
    val serial: String? = null,
    /** Address on the way (e.g. a Tailscale address), tried when the home address does not answer. */
    val remoteHost: String? = null,
) {
    val printerModel: PrinterModel get() = PrinterModel.from(model)

    val remoteAddress: String?
        get() = remoteHost?.trim()?.takeIf { it.isNotEmpty() && it != host }

    /** The same printer at its remote address. */
    val remote: PrinterConnection? get() = remoteAddress?.let { copy(host = it, remoteHost = null) }

    /** Bare host name or IP without scheme and port. */
    val hostOnly: String
        get() {
            var h = host.trim()
            h.indexOf("://").takeIf { it >= 0 }?.let { h = h.substring(it + 3) }
            if (h.startsWith("[")) return h.substring(0, (h.indexOf(']') + 1).coerceAtLeast(1))
            return h.substringBefore('/').substringBefore(':')
        }

    /** Port given in the host field ("192.168.1.5:7125"), if any. */
    val explicitPort: Int?
        get() {
            var h = host.trim()
            h.indexOf("://").takeIf { it >= 0 }?.let { h = h.substring(it + 3) }
            h = h.substringBefore('/')
            if (h.startsWith("[")) return h.substringAfter("]", "").removePrefix(":").toIntOrNull()
            return h.substringAfter(':', "").toIntOrNull()
        }

    fun toJson(): JSONObject = JSONObject().apply {
        put("id", id)
        put("name", name)
        put("host", host)
        apiKey?.let { put("apiKey", it) }
        put("model", model)
        put("kind", kind.raw)
        serial?.let { put("serial", it) }
        remoteHost?.let { put("remoteHost", it) }
    }

    companion object {
        fun fromJson(o: JSONObject) = PrinterConnection(
            id = o.optString("id").ifEmpty { UUID.randomUUID().toString().uppercase() },
            name = o.optString("name"),
            host = o.optString("host"),
            apiKey = o.strOrNull("apiKey"),
            model = o.strOrNull("model") ?: PrinterModel.SnapmakerU1.raw,
            kind = ConnectionKind.from(o.strOrNull("kind")),
            serial = o.strOrNull("serial"),
            remoteHost = o.strOrNull("remoteHost"),
        )

        fun listToJson(list: List<PrinterConnection>): String = JSONArray(list.map { it.toJson() }).toString()
        fun listFromJson(text: String?): List<PrinterConnection> =
            if (text.isNullOrBlank()) emptyList() else runCatching { JSONArray(text).objects().map(::fromJson) }.getOrDefault(emptyList())
    }
}

/** Error with a German message the app can show as is. */
open class PrinterException(message: String) : Exception(message)
class UnreachableException(reason: String) : PrinterException("Drucker nicht erreichbar: $reason")
class RejectedException(val code: Int, message: String) : PrinterException(message)
class UnsupportedException(message: String) : PrinterException(message)

data class PrinterEvent(
    val time: Long = System.currentTimeMillis(),
    val level: Level,
    val message: String,
    val source: String,
) {
    enum class Level { Info, Warning, Error }
}

/** How the speed of a running print can be changed. */
enum class SpeedControl {
    None,
    /** Fixed levels of the maker (1 silent, 2 standard, 3 sport) – Anycubic and Bambu. */
    Modes,
    /** Any percentage of the sliced speed (Klipper M220). */
    Percent;

    companion object {
        val modeNames = listOf("", "Leise", "Standard", "Sport")
        val percentPresets = listOf("Leise" to 50, "Normal" to 100, "Schnell" to 125)
        val percentRange = 30..150
    }
}

/** A file stored on the printer (Moonraker). */
data class RemoteFile(val path: String, val modified: Long, val size: Long)
