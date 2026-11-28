package de.makerslice.app.printer

import org.json.JSONArray
import org.json.JSONObject

/** Reads a JSON number however the printer wrote it (number, numeric string, boolean). */
fun jsonNumber(v: Any?): Double? = when (v) {
    null, JSONObject.NULL -> null
    is Number -> v.toDouble()
    is Boolean -> if (v) 1.0 else 0.0
    is String -> v.trim().toDoubleOrNull()
    else -> null
}

fun JSONObject.strOrNull(key: String): String? = if (has(key) && !isNull(key)) opt(key) as? String else null
fun JSONObject.num(key: String): Double? = if (has(key)) jsonNumber(opt(key)) else null
fun JSONObject.boolOrNull(key: String): Boolean? = if (has(key) && !isNull(key)) opt(key) as? Boolean else null
fun JSONObject.isPresent(key: String): Boolean = has(key) && !isNull(key)

fun JSONArray.values(): List<Any?> = (0 until length()).map { opt(it) }
fun JSONArray.objects(): List<JSONObject> = (0 until length()).mapNotNull { optJSONObject(it) }

fun parseObject(bytes: ByteArray): JSONObject? = runCatching { JSONObject(String(bytes, Charsets.UTF_8)) }.getOrNull()

/** "#RRGGBB" from "RRGGBBAA", "#rrggbb" or an [r, g, b] array. */
fun hexColor(v: Any?): String? = when (v) {
    is String -> v.removePrefix("#").takeIf { it.length >= 6 }?.let { "#" + it.substring(0, 6).uppercase() }
    is JSONArray -> if (v.length() >= 3) {
        val c = (0 until 3).map { (jsonNumber(v.opt(it)) ?: 0.0).toInt().coerceIn(0, 255) }
        String.format("#%02X%02X%02X", c[0], c[1], c[2])
    } else null
    else -> null
}
