package de.makerslice.app.ui

import java.text.DateFormat
import java.util.Date
import kotlin.math.roundToInt

object Format {
    /** "1 h 23 min", "12 min", "< 1 min". */
    fun duration(seconds: Double): String {
        val total = (seconds / 60).roundToInt()
        if (total < 1) return "< 1 min"
        val h = total / 60
        val m = total % 60
        return if (h > 0) "$h h $m min" else "$m min"
    }

    fun temperature(current: Double, target: Double): String =
        if (target > 0) "${current.roundToInt()} / ${target.roundToInt()} °C" else "${current.roundToInt()} °C"

    fun size(bytes: Long): String = when {
        bytes >= 1_000_000 -> String.format("%.1f MB", bytes / 1_000_000.0)
        bytes >= 1_000 -> "${bytes / 1000} KB"
        else -> "$bytes B"
    }

    fun time(millis: Long): String = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(Date(millis))
}
