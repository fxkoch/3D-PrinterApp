package de.makerslice.app.printer

import org.json.JSONArray
import org.json.JSONObject

/** Snapshot of a printer's state (port of the iPhone app's `PrinterStatus`). */
data class PrinterStatus(
    val state: JobState = JobState.Unknown,
    /** The printer says it is idle: "failed"/"finished" is only the result of the last job. */
    val isIdle: Boolean = false,
    val stateMessage: String? = null,
    val fileName: String? = null,
    /** 0…1 */
    val progress: Double = 0.0,
    val printDuration: Double = 0.0,
    val currentLayer: Int? = null,
    val totalLayers: Int? = null,
    val bed: Heater = Heater(0.0, 0.0),
    /** Index = tool (extruder, extruder1, …). */
    val tools: List<Heater> = emptyList(),
    val activeTool: Int? = null,
    val filaments: List<LoadedFilament> = emptyList(),
    val chamber: Heater? = null,
    val fanPercent: Double? = null,
    val auxFanPercent: Double? = null,
    /** 1 silent, 2 standard, 3 sport (Anycubic, Bambu). */
    val speedMode: Int? = null,
    /** Klipper speed factor in percent. */
    val speedPercent: Double? = null,
    val lightOn: Boolean? = null,
    val filamentBox: FilamentBox? = null,
    val ace: MultiACE? = null,
    val firmware: String? = null,
    val cameraStreamUrl: String? = null,
    val reportedRemainingSeconds: Double? = null,
    /** Anycubic task id of the running job. */
    val taskId: String? = null,
    /**
     * Bambu: the printer only takes commands from software Bambu authorized (firmware "authorization control" without
     * developer mode) – from the report flags; null when unknown.
     */
    val needsAuthorization: Boolean? = null,
) {
    enum class JobState(val raw: String, val displayName: String) {
        Standby("standby", "Bereit"),
        Printing("printing", "Druckt"),
        Paused("paused", "Pausiert"),
        Complete("complete", "Fertig"),
        Cancelled("cancelled", "Abgebrochen"),
        Error("error", "Fehler"),
        Unknown("unknown", "Unbekannt");

        companion object {
            fun from(raw: String?) = entries.firstOrNull { it.raw == raw } ?: Unknown
        }
    }

    data class Heater(val temperature: Double, val target: Double)

    data class LoadedFilament(
        val present: Boolean,
        val vendor: String? = null,
        val type: String? = null,
        val subType: String? = null,
        /** "#RRGGBB" */
        val color: String? = null,
    ) {
        val displayName: String
            get() = if (!present) "Leer" else listOfNotNull(vendor, type, subType)
                .filter { it != "NONE" && it.isNotEmpty() }.joinToString(" ").ifEmpty { "Unbekannt" }
    }

    data class FilamentBox(
        val temperature: Double? = null,
        val humidity: Double? = null,
        val drying: Boolean = false,
        val dryingTarget: Double? = null,
        val dryingRemainingMinutes: Double? = null,
        val activeSlot: Int? = null,
    )

    /** Anycubic ACE Pro units on a Snapmaker U1 (multiACE add-on). */
    data class MultiACE(val mode: String, val units: List<AceUnit>, val swapInProgress: Boolean) {
        data class AceUnit(val index: Int, val model: String, val humidity: Double?, val temperature: Double?, val drying: Boolean)
    }

    val isActive: Boolean get() = state == JobState.Printing || state == JobState.Paused

    /** Remaining time: the printer's own figure, else estimated from progress. */
    val remainingSeconds: Double?
        get() {
            if (!isActive) return null
            reportedRemainingSeconds?.let { return it }
            if (progress <= 0.01) return null
            return printDuration / progress - printDuration
        }

    companion object {
        /** Objects requested from Klipper. */
        val queryObjects = listOf(
            "print_stats", "virtual_sdcard", "display_status", "heater_bed",
            "extruder", "extruder1", "extruder2", "extruder3", "toolhead", "gcode_move", "print_task_config", "ace",
        )

        // MARK: Moonraker

        /** Parses the `status` object of `/printer/objects/query`. */
        fun fromMoonraker(status: JSONObject): PrinterStatus {
            var s = PrinterStatus()
            status.optJSONObject("print_stats")?.let { ps ->
                ps.strOrNull("state")?.let { s = s.copy(state = JobState.from(it)) }
                ps.strOrNull("message")?.let { s = s.copy(stateMessage = it.ifEmpty { null }) }
                ps.strOrNull("filename")?.let { s = s.copy(fileName = it.ifEmpty { null }) }
                ps.num("print_duration")?.let { s = s.copy(printDuration = it) }
                ps.optJSONObject("info")?.let { info ->
                    info.num("current_layer")?.let { s = s.copy(currentLayer = it.toInt()) }
                    info.num("total_layer")?.let { s = s.copy(totalLayers = it.toInt()) }
                }
            }
            val display = status.optJSONObject("display_status")?.num("progress")
            val sd = status.optJSONObject("virtual_sdcard")?.num("progress")
            (display ?: sd)?.let { s = s.copy(progress = it) }
            status.optJSONObject("heater_bed")?.let { b ->
                s = s.copy(bed = Heater(b.num("temperature") ?: 0.0, b.num("target") ?: 0.0))
            }
            val tools = mutableListOf<Heater>()
            listOf("extruder", "extruder1", "extruder2", "extruder3").forEachIndexed { i, name ->
                val e = status.optJSONObject(name) ?: return@forEachIndexed
                while (tools.size <= i) tools.add(Heater(0.0, 0.0))
                tools[i] = Heater(e.num("temperature") ?: 0.0, e.num("target") ?: 0.0)
            }
            s = s.copy(tools = tools)
            status.optJSONObject("gcode_move")?.num("speed_factor")?.let { s = s.copy(speedPercent = Math.round(it * 100).toDouble()) }
            status.optJSONObject("toolhead")?.strOrNull("extruder")?.let { ext ->
                s = s.copy(activeTool = if (ext == "extruder") 0 else ext.removePrefix("extruder").toIntOrNull())
            }
            status.optJSONObject("print_task_config")?.let { cfg ->
                val exist = cfg.optJSONArray("filament_exist")?.values() ?: emptyList()
                val vendors = cfg.optJSONArray("filament_vendor")?.values() ?: emptyList()
                val types = cfg.optJSONArray("filament_type")?.values() ?: emptyList()
                val subTypes = cfg.optJSONArray("filament_sub_type")?.values() ?: emptyList()
                val colors = cfg.optJSONArray("filament_color_rgba")?.values() ?: emptyList()
                val count = maxOf(exist.size, types.size, colors.size)
                if (count > 0) {
                    s = s.copy(filaments = (0 until count).map { i ->
                        fun str(a: List<Any?>) = a.getOrNull(i) as? String
                        val present = exist.getOrNull(i)?.let { (it as? Boolean) ?: ((jsonNumber(it) ?: 0.0) != 0.0) } ?: true
                        LoadedFilament(present, str(vendors), str(types), str(subTypes), str(colors)?.let { "#" + it.take(6) })
                    })
                }
            }
            status.optJSONObject("ace")?.let { s = s.withMultiACE(it) }
            return s
        }

        // MARK: Anycubic

        fun anycubicState(state: String, pause: Double?): JobState {
            if (pause == 1.0 || pause == 2.0) return JobState.Paused
            return when (state) {
                "printing", "resumed", "resuming", "preheating", "auto_leveling", "vibrating", "flow_calibrating", "updated", "busy" -> JobState.Printing
                "paused", "pausing" -> JobState.Paused
                "finished", "complete", "done" -> JobState.Complete
                "stoped", "stopped", "canceled", "cancelled", "stopping" -> JobState.Cancelled
                "failed" -> JobState.Error
                "free" -> JobState.Standby
                else -> JobState.Printing
            }
        }

        /** Bambu error codes as the printer's display shows them: "0300-4012". */
        fun bambuErrorText(code: Long): String {
            val hex = String.format("%08X", code)
            val formatted = "${hex.substring(0, 4)}-${hex.substring(4)}"
            return when (hex.substring(0, 4)) {
                "0700" -> "AMS-Meldung $formatted: Filament oder AMS-Slot prüfen."
                "0300" -> "Bewegungsfehler $formatted: Achsen, Riemen und Druckkopf prüfen."
                "0500" -> "Systemmeldung $formatted: Details am Drucker-Display."
                "0C00" -> "Kamera/Erste-Schicht-Prüfung $formatted: Haftung am Bett prüfen."
                else -> "Druckermeldung $formatted: Details am Drucker-Display."
            }
        }
    }

    private fun withMultiACE(ace: JSONObject): PrinterStatus {
        val units = (ace.optJSONArray("aces")?.objects() ?: emptyList()).mapIndexed { i, u ->
            val dryer = u.optJSONObject("dryer_status")
            MultiACE.AceUnit(
                index = u.num("idx")?.toInt() ?: i,
                model = u.strOrNull("model") ?: "ACE",
                humidity = u.num("humidity_effective") ?: u.num("humidity"),
                temperature = u.num("temp"),
                drying = dryer?.strOrNull("status") in setOf("drying", "keeping", "heating", "running"),
            )
        }
        var filaments = this.filaments.toMutableList()
        ace.optJSONObject("head_source")?.let { sources ->
            for (key in sources.keys()) {
                val head = key.toIntOrNull() ?: continue
                if (head !in 0..3) continue
                val src = sources.optJSONObject(key) ?: continue
                val type = src.strOrNull("type")?.ifEmpty { null } ?: continue
                while (filaments.size <= head) filaments.add(LoadedFilament(false))
                filaments[head] = LoadedFilament(true, src.strOrNull("brand")?.ifEmpty { null }, type,
                    src.strOrNull("subtype")?.ifEmpty { null }, hexColor(src.opt("color")))
            }
        }
        val first = units.firstOrNull()
        return copy(
            ace = MultiACE(ace.strOrNull("mode") ?: "normal", units, ace.optBoolean("swap_in_progress", false)),
            filaments = filaments,
            filamentBox = first?.let { FilamentBox(it.temperature, it.humidity, it.drying) } ?: filamentBox,
        )
    }

    /** Merges one Anycubic MQTT report (`type` = topic kind, `data` = payload "data"). */
    fun applyAnycubic(type: String, data: JSONObject): PrinterStatus {
        var s = this
        fun temps(t: JSONObject) {
            val tool = s.tools.firstOrNull() ?: Heater(0.0, 0.0)
            s = s.copy(
                tools = listOf(Heater(t.num("curr_nozzle_temp") ?: tool.temperature, t.num("target_nozzle_temp") ?: tool.target)) + s.tools.drop(1),
                bed = Heater(t.num("curr_hotbed_temp") ?: s.bed.temperature, t.num("target_hotbed_temp") ?: s.bed.target),
            )
            t.num("curr_chamber_temp")?.let { s = s.copy(chamber = Heater(it, t.num("target_chamber_temp") ?: s.chamber?.target ?: 0.0)) }
        }
        fun project(p: JSONObject) {
            p.num("progress")?.let { s = s.copy(progress = it / 100) }
            p.num("curr_layer")?.let { s = s.copy(currentLayer = it.toInt()) }
            p.num("total_layers")?.let { s = s.copy(totalLayers = it.toInt()) }
            p.num("remain_time")?.let { s = s.copy(reportedRemainingSeconds = it * 60) }
            p.num("print_time")?.let { s = s.copy(printDuration = it) }
            p.strOrNull("filename")?.takeIf { it.isNotEmpty() }?.let { s = s.copy(fileName = it) }
            (p.opt("taskid") ?: p.opt("task_id"))?.takeIf { it != JSONObject.NULL }?.let { s = s.copy(taskId = it.toString()) }
            p.strOrNull("state")?.let { s = s.copy(state = anycubicState(it, p.num("pause"))) }
        }
        when (type) {
            "info" -> {
                data.optJSONObject("temp")?.let(::temps)
                data.strOrNull("version")?.let { s = s.copy(firmware = it) }
                data.num("print_speed_mode")?.let { s = s.copy(speedMode = it.toInt()) }
                data.num("fan_speed_pct")?.let { s = s.copy(fanPercent = it) }
                data.num("aux_fan_speed_pct")?.let { s = s.copy(auxFanPercent = it) }
                val top = data.strOrNull("state")
                s = s.copy(isIdle = top == "free")
                val project = data.optJSONObject("project")
                if (project != null && project.length() > 0) {
                    project(project)
                    // While a job starts the printer reports `project.state: null` and only the top-level state.
                    if (!project.isPresent("state") && top != null) s = s.copy(state = anycubicState(top, project.num("pause")))
                } else if (top == "busy" && s.state != JobState.Paused) {
                    s = s.copy(state = JobState.Printing)
                } else if (top == "free") {
                    if (s.state == JobState.Printing || s.state == JobState.Paused || s.state == JobState.Unknown) s = s.copy(state = JobState.Standby)
                    data.optJSONObject("last_project")?.let { last ->
                        last.strOrNull("state")?.let { st ->
                            val js = anycubicState(st, null)
                            if (js == JobState.Complete || js == JobState.Cancelled || js == JobState.Error) s = s.copy(state = js)
                        }
                        last.strOrNull("filename")?.let { s = s.copy(fileName = it) }
                    }
                }
                data.optJSONObject("urls")?.strOrNull("rtspUrl")?.let { s = s.copy(cameraStreamUrl = it) }
            }
            "tempature", "temperature" -> temps(data)
            "fan" -> {
                data.num("fan_speed_pct")?.let { s = s.copy(fanPercent = it) }
                data.num("aux_fan_speed_pct")?.let { s = s.copy(auxFanPercent = it) }
            }
            "print" -> if (data.has("progress")) project(data)
            "light" -> {
                val light = data.optJSONArray("lights")?.optJSONObject(0) ?: data
                light.num("status")?.let { s = s.copy(lightOn = it != 0.0) }
            }
            "multiColorBox" -> {
                val box = data.optJSONArray("multi_color_box")?.optJSONObject(0) ?: return s
                var fb = s.filamentBox ?: FilamentBox()
                box.num("temp")?.let { fb = fb.copy(temperature = it) }
                val dry = box.optJSONObject("drying_status")
                (box.num("humidity") ?: dry?.num("humidity"))?.let { fb = fb.copy(humidity = it) }
                if (dry != null) {
                    dry.num("status")?.let { fb = fb.copy(drying = it != 0.0) }
                    dry.num("target_temp")?.let { fb = fb.copy(dryingTarget = it) }
                    dry.num("remain_time")?.let { fb = fb.copy(dryingRemainingMinutes = it) }
                }
                box.num("loaded_slot")?.let { fb = fb.copy(activeSlot = if (it >= 0) it.toInt() else null) }
                s = s.copy(filamentBox = fb)
                box.optJSONArray("slots")?.objects()?.let { slots ->
                    val list = s.filaments.toMutableList()
                    for (slot in slots) {
                        val idx = slot.num("index")?.toInt() ?: continue
                        if (idx !in 0 until 16) continue
                        while (list.size <= idx) list.add(LoadedFilament(false))
                        val t = slot.strOrNull("type") ?: ""
                        list[idx] = LoadedFilament(t.isNotEmpty(), slot.strOrNull("sku")?.ifEmpty { null }?.let { "Anycubic" },
                            t.ifEmpty { null }, null, hexColor(slot.opt("color")))
                    }
                    s = s.copy(filaments = list)
                }
            }
        }
        return s
    }

    /** Merges one `print` object of a Bambu report (full state on `pushall`, changes afterwards). */
    fun applyBambu(p: JSONObject): PrinterStatus {
        var s = this
        p.strOrNull("gcode_state")?.let { gs ->
            when (gs) {
                "IDLE" -> JobState.Standby
                "PREPARE", "RUNNING" -> JobState.Printing
                "PAUSE" -> JobState.Paused
                "FINISH" -> JobState.Complete
                "FAILED" -> JobState.Error
                else -> null
            }?.let { s = s.copy(state = it) }
        }
        p.num("print_error")?.toLong()?.let { code ->
            s = when {
                code == 0L -> if (s.state == JobState.Error) s.copy(stateMessage = null) else s
                code == 50348044L -> s.copy(state = if (s.state == JobState.Error) JobState.Cancelled else s.state, stateMessage = "Druck wurde abgebrochen.")
                else -> s.copy(stateMessage = bambuErrorText(code))
            }
        }
        p.num("mc_percent")?.let { s = s.copy(progress = (it / 100).coerceIn(0.0, 1.0)) }
        p.num("mc_remaining_time")?.let { s = s.copy(reportedRemainingSeconds = it * 60) }
        p.num("layer_num")?.let { s = s.copy(currentLayer = it.toInt()) }
        p.num("total_layer_num")?.let { s = s.copy(totalLayers = it.toInt()) }
        (p.strOrNull("gcode_file") ?: p.strOrNull("subtask_name"))?.takeIf { it.isNotEmpty() }?.let { s = s.copy(fileName = it) }
        if (p.has("nozzle_temper") || p.has("nozzle_target_temper")) {
            val cur = s.tools.firstOrNull() ?: Heater(0.0, 0.0)
            s = s.copy(tools = listOf(Heater(p.num("nozzle_temper") ?: cur.temperature, p.num("nozzle_target_temper") ?: cur.target)))
        }
        if (p.has("bed_temper") || p.has("bed_target_temper")) {
            s = s.copy(bed = Heater(p.num("bed_temper") ?: s.bed.temperature, p.num("bed_target_temper") ?: s.bed.target))
        }
        p.num("chamber_temper")?.let { s = s.copy(chamber = Heater(it, s.chamber?.target ?: 0.0)) }
        p.num("cooling_fan_speed")?.let { s = s.copy(fanPercent = Math.round(it / 15 * 100).toDouble()) }
        p.num("big_fan1_speed")?.let { s = s.copy(auxFanPercent = Math.round(it / 15 * 100).toDouble()) }
        p.num("spd_lvl")?.let { s = s.copy(speedMode = it.toInt().coerceIn(1, 3)) }
        p.optJSONArray("lights_report")?.objects()?.forEach { l ->
            if (l.strOrNull("node") == "chamber_light") s = s.copy(lightOn = l.strOrNull("mode") == "on")
        }
        p.optJSONObject("ams")?.let { s = s.withBambuAMS(it) }
        // "fun" (hex) bit 0x20000000: commands need Bambu's signature; older firmware reports it in flag3 bit 0x10.
        val fn = p.strOrNull("fun")?.takeIf { it.isNotEmpty() }?.toLongOrNull(16)
        if (fn != null) s = s.copy(needsAuthorization = (fn and 0x20000000L) != 0L)
        else p.num("flag3")?.toLong()?.let { s = s.copy(needsAuthorization = (it and 0x10L) != 0L) }
        return s
    }

    private fun withBambuAMS(ams: JSONObject): PrinterStatus {
        val units = ams.optJSONArray("ams")?.objects() ?: return this
        val slots = mutableListOf<LoadedFilament>()
        var humidity: Double? = null
        for (unit in units) {
            // AMS 2 Pro/HT report %; the classic AMS only a level 1 (wet) … 5 (dry).
            val percent = unit.num("humidity_raw") ?: unit.num("humidity")?.let { mapOf(1 to 85.0, 2 to 70.0, 3 to 50.0, 4 to 30.0, 5 to 15.0)[it.toInt()] }
            percent?.let { humidity = maxOf(humidity ?: 0.0, it) }
            for (tray in unit.optJSONArray("tray")?.objects() ?: emptyList()) {
                val type = tray.strOrNull("tray_type") ?: ""
                val uuid = tray.strOrNull("tray_uuid")
                slots.add(LoadedFilament(
                    present = type.isNotEmpty(),
                    vendor = uuid?.takeIf { u -> u.any { it != '0' } }?.let { "Bambu Lab" },
                    type = type.ifEmpty { null },
                    subType = tray.strOrNull("tray_sub_brands")?.ifEmpty { null },
                    color = if (type.isEmpty()) null else tray.strOrNull("tray_color")?.takeIf { it.length >= 6 }?.let { "#" + it.substring(0, 6) },
                ))
            }
        }
        var box = filamentBox ?: FilamentBox()
        humidity?.let { box = box.copy(humidity = it) }
        ams.num("tray_now")?.let { box = box.copy(activeSlot = if (it < 254) it.toInt() else null) }
        return copy(filaments = if (slots.isNotEmpty()) slots else filaments, filamentBox = box)
    }
}

/** For tests and logs: the first n characters of a JSON array. */
internal fun JSONArray.preview(n: Int = 200) = toString().take(n)
