package de.makerslice.app.printer

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.zip.CRC32
import java.util.zip.ZipInputStream
import javax.net.ssl.SSLSocket

/** Bambu Lab models the app knows (keys = `PrinterConnection.model`). */
object BambuModel {
    const val P1S = "bambuP1S"
    const val A1 = "bambuA1"

    /** The model ID the printer checks in `slice_info.config`. */
    val modelIds = mapOf(P1S to "C12", A1 to "N2S")

    /** From a G-code header ("; printer_model = Bambu Lab A1"); null for models the app does not support. */
    fun modelIdForName(name: String): String? = when (name.trim().lowercase()) {
        "bambu lab p1s" -> modelIds[P1S]
        "bambu lab a1" -> modelIds[A1]
        else -> null
    }

    /** The serial number names the model: 01P… P1S, 039… A1. Only a hint for the setup form. */
    fun modelForSerial(serial: String): String? {
        val s = serial.trim().uppercase()
        return when {
            s.startsWith("01P") -> P1S
            s.startsWith("039") -> A1
            else -> null
        }
    }
}

/** Wraps G-code into the `.gcode.3mf` container Bambu printers print from. */
object BambuPackage {
    data class Info(val seconds: Int = 0, val grams: Double = 0.0, val types: List<String> = emptyList(),
                    val colors: List<String> = emptyList(), val gramsPerSlot: List<Double> = emptyList(), val printerModel: String? = null)

    fun info(gcode: ByteArray): Info {
        val head = String(gcode, 0, minOf(gcode.size, 400_000), Charsets.UTF_8)
        val tail = if (gcode.size > 400_000) String(gcode, maxOf(400_000, gcode.size - 60_000), minOf(60_000, gcode.size - 400_000), Charsets.UTF_8) else ""
        var info = Info()
        for (line in (head + "\n" + tail).lineSequence()) {
            if (!line.startsWith("; ")) continue
            val l = line.substring(2)
            fun value(key: String) = if (l.startsWith("$key = ")) l.substring(key.length + 3) else null
            value("estimated printing time (normal mode)")?.let { info = info.copy(seconds = parseDuration(it)) }
                ?: value("total filament used [g]")?.let { info = info.copy(grams = it.toDoubleOrNull() ?: info.grams) }
                ?: value("filament_type")?.takeIf { info.types.isEmpty() }?.let { info = info.copy(types = it.split(";")) }
                ?: value("filament_colour")?.takeIf { info.colors.isEmpty() }?.let { info = info.copy(colors = it.split(";")) }
                ?: value("printer_model")?.takeIf { info.printerModel == null && it.isNotBlank() }?.let { info = info.copy(printerModel = it.trim()) }
                ?: value("filament used [g]")?.takeIf { info.gramsPerSlot.isEmpty() }?.let { v ->
                    info = info.copy(gramsPerSlot = v.split(",").mapNotNull { it.trim().toDoubleOrNull() })
                }
        }
        return info
    }

    /** "1d 2h 3m 4s" → seconds. */
    fun parseDuration(text: String): Int = text.split(" ").sumOf { part ->
        val n = part.dropLast(1).toIntOrNull() ?: 0
        when (part.lastOrNull()) { 'd' -> n * 86400; 'h' -> n * 3600; 'm' -> n * 60; 's' -> n; else -> 0 }
    }

    fun md5Upper(data: ByteArray) = AnycubicHandshake.md5Hex(data).uppercase()

    /** The finished container; the model ID comes from the G-code header, else from the printer, else the P1S. */
    fun make(gcode: ByteArray, name: String, modelId: String? = null): ByteArray {
        val info = info(gcode)
        val printerModelId = info.printerModel?.let(BambuModel::modelIdForName) ?: modelId ?: BambuModel.modelIds.getValue(BambuModel.P1S)
        val filaments = info.gramsPerSlot.withIndex().filter { it.value > 0 }.joinToString("") { (i, g) ->
            val type = info.types.getOrNull(i) ?: "PLA"
            val color = info.colors.getOrNull(i) ?: "#FFFFFF"
            "    <filament id=\"${i + 1}\" tray_info_idx=\"\" type=\"${xml(type)}\" color=\"${xml(color)}\" used_m=\"${"%.2f".format(java.util.Locale.US, g / 3.0)}\" used_g=\"${"%.2f".format(java.util.Locale.US, g)}\" />\n"
        }
        val sliceInfo = """
            <?xml version="1.0" encoding="UTF-8"?>
            <config>
              <header>
                <header_item key="X-BBL-Client-Type" value="slicer"/>
                <header_item key="X-BBL-Client-Version" value="01.10.00.00"/>
              </header>
              <plate>
                <metadata key="index" value="1"/>
                <metadata key="printer_model_id" value="$printerModelId"/>
                <metadata key="nozzle_diameters" value="0.4"/>
                <metadata key="prediction" value="${info.seconds}"/>
                <metadata key="weight" value="${"%.2f".format(java.util.Locale.US, info.grams)}"/>
            """.trimIndent() + "\n" + filaments + "  </plate>\n</config>\n"
        val files = listOf(
            "[Content_Types].xml" to CONTENT_TYPES.toByteArray(),
            "_rels/.rels" to RELS.toByteArray(),
            "3D/3dmodel.model" to model(name).toByteArray(),
            "Metadata/slice_info.config" to sliceInfo.toByteArray(),
            "Metadata/plate_1.gcode" to gcode,
            "Metadata/plate_1.gcode.md5" to md5Upper(gcode).toByteArray(),
        )
        return zip(files)
    }

    /** The MD5 a .gcode.3mf carries for its first plate (Bambu Studio writes it), or computed from the G-code. */
    fun plateMd5(package3mf: ByteArray): String? {
        ZipInputStream(ByteArrayInputStream(package3mf)).use { z ->
            var md5: String? = null
            var gcode: ByteArray? = null
            while (true) {
                val e = z.nextEntry ?: break
                when (e.name) {
                    "Metadata/plate_1.gcode.md5" -> md5 = String(z.readBytes()).trim().uppercase()
                    "Metadata/plate_1.gcode" -> gcode = z.readBytes()
                }
            }
            return md5 ?: gcode?.let(::md5Upper)
        }
    }

    /** What the app needs from a sliced Bambu 3MF: MD5 of the first plate, model ID it was sliced for, number of filaments. */
    data class Plate(val md5: String, val modelId: String?, val filaments: Int)

    fun read3mf(package3mf: ByteArray): Plate? {
        var md5: String? = null
        var gcodeMd5: String? = null
        var config = ""
        ZipInputStream(ByteArrayInputStream(package3mf)).use { z ->
            while (true) {
                val e = z.nextEntry ?: break
                when (e.name) {
                    "Metadata/plate_1.gcode.md5" -> md5 = String(z.readBytes()).trim().uppercase()
                    "Metadata/plate_1.gcode" -> gcodeMd5 = if (md5 == null) md5Upper(z.readBytes()) else null
                    "Metadata/slice_info.config" -> config = String(z.readBytes(), Charsets.UTF_8)
                }
            }
        }
        val sum = md5 ?: gcodeMd5 ?: return null
        val modelId = Regex("""key="printer_model_id" value="([^"]*)"""").find(config)?.groupValues?.get(1)?.ifEmpty { null }
        val filaments = Regex("""<filament id="(\d+)"""").findAll(config).mapNotNull { it.groupValues[1].toIntOrNull() }.maxOrNull() ?: 1
        return Plate(sum, modelId, filaments)
    }

    private fun xml(s: String) = s.replace("&", "&amp;").replace("\"", "&quot;").replace("<", "&lt;")

    private const val CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="gcode" ContentType="text/x.gcode"/>
 <Default Extension="md5" ContentType="text/plain"/>
 <Default Extension="config" ContentType="text/xml"/>
</Types>"""

    private const val RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""

    private fun model(name: String) = """<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">
 <metadata name="Application">BambuStudio-01.10.00.00</metadata>
 <metadata name="BambuStudio:3mfVersion">1</metadata>
 <metadata name="Title">${xml(name)}</metadata>
 <resources/>
 <build/>
</model>"""

    /** Stored (uncompressed) ZIP – the printer reads the G-code straight from the SD card. */
    fun zip(files: List<Pair<String, ByteArray>>): ByteArray {
        // Sized once: a growing buffer would hold up to four copies of a large G-code at the same time.
        val out = ByteArrayOutputStream(files.sumOf { it.second.size + 2 * it.first.length + 100 } + 64)
        val central = ByteArrayOutputStream()
        fun ByteArrayOutputStream.le16(v: Int) { write(v and 0xff); write((v shr 8) and 0xff) }
        fun ByteArrayOutputStream.le32(v: Long) { for (i in 0 until 4) write(((v shr (8 * i)) and 0xff).toInt()) }
        for ((name, data) in files) {
            val crc = CRC32().apply { update(data) }.value
            val nameBytes = name.toByteArray(Charsets.UTF_8)
            val offset = out.size().toLong()
            out.le32(0x04034b50); out.le16(20); out.le16(0); out.le16(0); out.le16(0); out.le16(0x21); out.le32(crc)
            out.le32(data.size.toLong()); out.le32(data.size.toLong()); out.le16(nameBytes.size); out.le16(0); out.write(nameBytes)
            out.write(data)
            central.le32(0x02014b50); central.le16(20); central.le16(20); central.le16(0); central.le16(0); central.le16(0); central.le16(0x21)
            central.le32(crc); central.le32(data.size.toLong()); central.le32(data.size.toLong()); central.le16(nameBytes.size)
            central.le16(0); central.le16(0); central.le16(0); central.le16(0); central.le32(0); central.le32(offset); central.write(nameBytes)
        }
        val centralOffset = out.size().toLong()
        out.write(central.toByteArray())
        out.le32(0x06054b50); out.le16(0); out.le16(0); out.le16(files.size); out.le16(files.size)
        out.le32(central.size().toLong()); out.le32(centralOffset); out.le16(0)
        return out.toByteArray()
    }
}

/** Implicit FTPS (port 990) as Bambu printers offer it: user "bblp", the access code as password, passive mode. */
class BambuFtps(private val host: String, private val port: Int = 990, private val accessCode: String) {
    private var control: SSLSocket? = null
    private val buffer = StringBuilder()

    private fun reply(): Pair<Int, String> {
        val input = control?.inputStream ?: throw UnreachableException("Nicht verbunden")
        val lines = mutableListOf<String>()
        while (true) {
            var idx = buffer.indexOf("\r\n")
            while (idx >= 0) {
                val line = buffer.substring(0, idx)
                buffer.delete(0, idx + 2)
                lines.add(line)
                if (line.length >= 4 && line.substring(0, 3).toIntOrNull() != null && line[3] == ' ') {
                    return line.substring(0, 3).toInt() to lines.joinToString("\n")
                }
                idx = buffer.indexOf("\r\n")
            }
            val chunk = ByteArray(8192)
            val n = input.read(chunk)
            if (n < 0) throw UnreachableException("Verbindung vom Drucker geschlossen")
            buffer.append(String(chunk, 0, n, Charsets.UTF_8))
        }
    }

    private fun command(line: String, expect: IntRange = 200..399): Pair<Int, String> {
        val out = control?.outputStream ?: throw UnreachableException("Nicht verbunden")
        out.write("$line\r\n".toByteArray()); out.flush()
        val r = reply()
        if (r.first !in expect) throw RejectedException(r.first, explain(r.first, r.second, line))
        return r
    }

    private fun explain(code: Int, text: String, command: String) = when {
        code == 530 -> "Zugangscode falsch."
        command.startsWith("STOR") -> "Datei konnte nicht gespeichert werden – ist eine microSD-Karte im Drucker? ($text)"
        else -> text
    }

    /** Stores [data] as [name] in the printer's root folder. */
    suspend fun upload(data: ByteArray, name: String) = withContext(Dispatchers.IO) {
        control = PrinterTls.connect(host, port, timeoutMs = 10_000).also { it.soTimeout = 30_000 }
        try {
            val hello = reply()
            if (hello.first != 220) throw RejectedException(hello.first, hello.second)
            command("USER bblp", 230..331)
            command("PASS $accessCode", 230..230)
            command("PBSZ 0")
            command("PROT P")
            command("TYPE I")
            val pasv = command("PASV", 227..227)
            val dataPort = passivePort(pasv.second) ?: throw PrinterException("Unerwartete Antwort vom Drucker.")
            // The data channel reuses the control channel's TLS session (the printer insists on it).
            val dataSocket = PrinterTls.connect(host, dataPort, timeoutMs = 10_000, sessionPeerPort = port)
            try {
                val out = control!!.outputStream
                out.write("STOR $name\r\n".toByteArray()); out.flush()
                val start = reply()
                if (start.first !in 100..199) throw RejectedException(start.first, explain(start.first, start.second, "STOR"))
                dataSocket.outputStream.let { it.write(data); it.flush() }
                // A clean TLS end (close_notify) tells the server the file is complete. Java half-closes; Android's TLS
                // (Conscrypt) does not support that and sends close_notify on close().
                if (runCatching { dataSocket.shutdownOutput() }.isSuccess) runCatching { dataSocket.inputStream.read() }
            } finally {
                runCatching { dataSocket.close() }
            }
            val done = reply()
            if (done.first != 226 && done.first != 250) throw RejectedException(done.first, explain(done.first, done.second, "STOR"))
            runCatching { command("QUIT", 200..299) }
        } finally {
            runCatching { control?.close() }
            control = null
            buffer.clear()
        }
        Unit
    }

    companion object {
        /** Port from "227 Entering Passive Mode (h1,h2,h3,h4,p1,p2)". */
        fun passivePort(text: String): Int? {
            val inner = text.substringAfter("(", "").substringBefore(")", "")
            val n = inner.split(",").mapNotNull { it.trim().toIntOrNull() }
            return if (n.size == 6) n[4] * 256 + n[5] else null
        }
    }
}

/**
 * Bambu Lab printers (P1S, A1) in LAN mode: MQTT over TLS on 8883 (user "bblp", the access code as password), FTPS on
 * 990 for the print file. Protocol as documented by the community (OpenBambuAPI, bambulabs_api, ha-bambulab).
 *
 * With [cloud] the same MQTT messages go through the Bambu Cloud broker (account login instead of the access code).
 * Current firmware ignores control commands of other apps there – the app then only shows the status.
 */
class BambuLanClient(override val connection: PrinterConnection, val cloud: BambuCloud.Broker? = null) : PrinterDriver {
    /** Standard ports; other values only for the virtual printer. */
    var mqttPort = 8883
    var ftpsPort = 990
    var cameraPort = 6000

    /** The chamber camera – only on the direct way (home network or VPN), never over the cloud. */
    val camera: BambuCamera? get() = if (cloud == null && accessCode.isNotEmpty()) BambuCamera(connection.hostOnly, accessCode, cameraPort) else null

    private val connectLock = Mutex()
    @Volatile private var session: MqttSession? = null
    @Volatile private var disposed = false
    private val waiters = ConcurrentHashMap<String, CompletableDeferred<Pair<String, String>>>()
    private val lock = Any()
    private var cached = PrinterStatus()
    @Volatile private var gotReport = false
    @Volatile private var lastPushAll = 0L
    @Volatile private var lastPing = 0L
    /** Last message from the printer – a silent printer is reported as unreachable, not with an old status. */
    @Volatile private var lastMessageAt = 0L
    private var sequence = 100
    private val events = ArrayDeque<PrinterEvent>()

    private val serial get() = (connection.serial ?: "").trim().uppercase()
    private val accessCode get() = (connection.apiKey ?: "").trim()
    /** The A1 has an AMS lite without humidity sensor and no chamber temperature. */
    private val isA1 get() = connection.model == BambuModel.A1

    /** A switch only when the printer reports a light (also over the cloud: the light is the one thing Bambu allows there). */
    override val hasLight: Boolean get() = synchronized(lock) { cached.lightOn != null }

    /** Over the cloud the app shows the status only (see the class comment). */
    override val readOnly: Boolean get() = cloud != null

    private fun log(level: PrinterEvent.Level, message: String) = synchronized(lock) {
        events.addLast(PrinterEvent(level = level, message = message, source = "Bambu Lab"))
        while (events.size > 300) events.removeFirst()
    }

    private fun nextSequence(): String = synchronized(lock) { sequence += 1; sequence.toString() }

    private suspend fun ensureConnected() = connectLock.withLock {
        if (session?.isOpen == true) return@withLock
        if (disposed) throw UnreachableException("Verbindung beendet")
        if (serial.isEmpty()) throw PrinterException("Bitte die Seriennummer des Druckers eintragen (steht auf dem Typenschild).")
        if (cloud == null && accessCode.isEmpty()) throw PrinterException("Bitte den Zugangscode eintragen (Drucker: Einstellungen → WLAN / LAN-Modus).")
        val s = MqttSession(cloud?.host ?: connection.hostOnly, cloud?.port ?: mqttPort, verifyCertificate = cloud?.verifyCertificate ?: false,
            onPublish = ::handleMessage) { reason ->
            waiters.values.forEach { it.completeExceptionally(UnreachableException(reason ?: "Verbindung getrennt")) }
            waiters.clear()
            log(PrinterEvent.Level.Warning, "Verbindung zum Drucker getrennt" + (reason?.let { ": $it" } ?: ""))
        }
        try {
            s.open("makerslice-" + UUID.randomUUID().toString().take(8), cloud?.username ?: "bblp", cloud?.password ?: accessCode) { code ->
                when {
                    cloud != null && (code == 4 || code == 5) -> "Die Anmeldung beim Bambu-Konto ist abgelaufen. Unter Einstellungen → Bambu-Konto neu anmelden."
                    code == 4 || code == 5 -> "Zugangscode falsch."
                    else -> "MQTT-Code $code"
                }
            }
        } catch (e: UnreachableException) {
            throw UnreachableException(if (cloud != null) "Keine Verbindung zur Bambu Cloud" else "Keine Antwort vom Drucker – LAN-Modus an? Gleiches WLAN?")
        }
        // disconnect() may have run while the connection was opened: then nothing may stay open.
        if (disposed) { s.close(); throw UnreachableException("Verbindung beendet") }
        session = s
        gotReport = false
        lastMessageAt = System.currentTimeMillis()
        s.subscribe("device/$serial/report")
        log(PrinterEvent.Level.Info, if (cloud != null) "Verbunden über die Bambu Cloud (nur Status)" else "Verbunden mit dem Drucker (LAN-Modus)")
        pushAll()
    }

    private fun handleMessage(topic: String, payload: ByteArray) {
        val json = parseObject(payload) ?: return
        lastMessageAt = System.currentTimeMillis()
        json.optJSONObject("print")?.let { print ->
            val seq = print.strOrNull("sequence_id")
            val result = print.strOrNull("result")
            if (seq != null && result != null && print.has("command") && (!print.has("gcode_state") || print.strOrNull("command") != "push_status")) {
                waiters.remove(seq)?.complete(result to (print.strOrNull("reason") ?: ""))
            }
            synchronized(lock) {
                val before = cached.state
                var s = cached.applyBambu(print)
                if (isA1) s = s.copy(chamber = null, filamentBox = s.filamentBox?.copy(humidity = null))
                cached = s
                if (print.has("gcode_state")) gotReport = true
                if (before != s.state && before != PrinterStatus.JobState.Unknown) {
                    events.addLast(PrinterEvent(level = if (s.state == PrinterStatus.JobState.Error) PrinterEvent.Level.Error else PrinterEvent.Level.Info,
                        message = "Status: ${s.state.displayName}", source = "Bambu Lab"))
                }
            }
        }
        json.optJSONObject("info")?.optJSONArray("module")?.objects()?.firstOrNull { it.strOrNull("name") == "ota" }?.let { ota ->
            synchronized(lock) { cached = cached.copy(firmware = ota.strOrNull("sw_ver")) }
        }
    }

    private fun publish(obj: JSONObject) {
        runCatching { session?.publish("device/$serial/request", obj.toString().toByteArray()) }
    }

    /** The full state – Bambu recommends asking for it rarely (it is large); changes come by themselves. */
    private fun pushAll() {
        lastPushAll = System.currentTimeMillis()
        publish(JSONObject().put("pushing", JSONObject().put("sequence_id", nextSequence()).put("command", "pushall")))
        ping()
    }

    /** A small request the printer always answers: shows that it is still there. */
    private fun ping() {
        lastPing = System.currentTimeMillis()
        publish(JSONObject().put("info", JSONObject().put("sequence_id", nextSequence()).put("command", "get_version")))
    }

    /** Sends a `print` command and waits for the printer's answer. */
    private suspend fun printCommand(command: String, extra: JSONObject = JSONObject()) {
        ensureConnected()
        val seq = nextSequence()
        val body = JSONObject(extra.toString()).put("sequence_id", seq).put("command", command)
        val waiter = CompletableDeferred<Pair<String, String>>()
        waiters[seq] = waiter
        withContext(Dispatchers.IO) { publish(JSONObject().put("print", body)) }
        val (result, reason) = withTimeoutOrNull(10_000) { waiter.await() } ?: run {
            waiters.remove(seq)
            throw PrinterException("Der Drucker hat den Befehl nicht bestätigt. ${hint()}")
        }
        if (result != "success") {
            log(PrinterEvent.Level.Error, "$command abgelehnt: $reason")
            throw RejectedException(0, "Befehl $command abgelehnt" + (if (reason.isEmpty()) "" else " ($reason)") + ". ${hint()}")
        }
    }

    private fun hint() = if (cloud != null) CLOUD_HINT else AUTHORIZATION_HINT

    override suspend fun status(): PrinterStatus = withContext(Dispatchers.IO) {
        ensureConnected()
        val now = System.currentTimeMillis()
        if (now - lastMessageAt > SILENCE_LIMIT_MS) {
            disconnect()
            disposed = false
            throw UnreachableException(if (cloud != null) "Der Drucker meldet sich nicht bei der Bambu Cloud – ausgeschaltet oder ohne WLAN?"
                else "Der Drucker meldet sich nicht mehr – ausgeschaltet oder ohne WLAN?")
        }
        if (now - lastPushAll > 300_000) pushAll() else if (now - lastPing > 20_000) ping()
        repeat(60) { if (!gotReport) delay(100) }
        if (!gotReport) throw PrinterException("Der Drucker sendet keinen Status. Stimmt die Seriennummer (Typenschild)? Ist der Drucker eingeschaltet?")
        synchronized(lock) { cached }
    }

    override suspend fun upload(data: ByteArray, fileName: String, startPrint: Boolean) = withContext(Dispatchers.IO) {
        if (cloud != null) throw UnsupportedException("Über die Bambu Cloud kann die App keine Dateien senden – das geht nur im Heimnetz (LAN-Modus mit Entwicklermodus) oder mit Bambu Handy / Bambu Studio.")
        val is3mf = fileName.lowercase().endsWith(".3mf")
        val base = fileName.replace(Regex("(?i)(\\.gcode)?\\.3mf$|\\.gcode$"), "")
        val safe = base.replace(Regex("[^A-Za-z0-9._-]"), "_")
        val pkg: ByteArray
        val md5: String
        val filaments: Int
        if (is3mf) {
            // A plate exported from Bambu Studio / OrcaSlicer ("Export plate sliced file") goes as it is.
            val info = BambuPackage.read3mf(data) ?: throw PrinterException("Die 3MF-Datei enthält keinen gesliceten Druck (Metadata/plate_1.gcode fehlt). In Bambu Studio „Druckplatte gesliced exportieren“ verwenden.")
            PrintFileCheck.checkBambuModelId(info.modelId, connection)
            pkg = data
            md5 = info.md5
            filaments = info.filaments
        } else {
            PrintFileCheck.check(data, fileName, connection.printerModel)
            val info = BambuPackage.info(data)
            pkg = BambuPackage.make(data, base, BambuModel.modelIds[connection.model])
            md5 = BambuPackage.md5Upper(data)
            filaments = maxOf(1, info.types.size, info.gramsPerSlot.size)
        }
        ensureConnected()
        // Never overwrite the file of a running job (the printer reads it from the SD card while printing).
        val active = synchronized(lock) { cached.isActive }
        val remote = if (active) "${safe}_${System.currentTimeMillis() / 1000}.gcode.3mf" else "$safe.gcode.3mf"
        BambuFtps(connection.hostOnly, ftpsPort, accessCode).upload(pkg, remote)
        log(PrinterEvent.Level.Info, "Datei $remote hochgeladen (${pkg.size / 1024} KB)")
        if (!startPrint) return@withContext
        val hasAMS = synchronized(lock) { cached.filaments.isNotEmpty() }
        printCommand("project_file", JSONObject().apply {
            put("param", "Metadata/plate_1.gcode")
            put("project_id", "0"); put("profile_id", "0"); put("task_id", "0"); put("subtask_id", "0")
            put("subtask_name", base)
            put("file", ""); put("url", "file:///sdcard/$remote"); put("md5", md5)
            put("timelapse", false); put("bed_type", "auto"); put("bed_leveling", true); put("flow_cali", false)
            put("vibration_cali", true); put("layer_inspect", false); put("use_ams", hasAMS)
            // Filament n of the file → AMS slot n (as the slicer assigned them); without AMS the external spool (254).
            put("ams_mapping", JSONArray(if (hasAMS) (0 until filaments.coerceAtMost(16)).toList() else listOf(254)))
        })
        log(PrinterEvent.Level.Info, "Druck von $base gestartet")
    }

    override suspend fun pause() = withContext(Dispatchers.IO) { printCommand("pause", JSONObject().put("param", "")) }
    override suspend fun resume() = withContext(Dispatchers.IO) { printCommand("resume", JSONObject().put("param", "")) }
    override suspend fun cancel() = withContext(Dispatchers.IO) { printCommand("stop", JSONObject().put("param", "")) }

    private suspend fun gcodeLine(line: String) = printCommand("gcode_line", JSONObject().put("param", "$line\n"))

    override val speedControl get() = SpeedControl.Modes
    /** "print_speed": 1 silent, 2 standard, 3 sport ("ludicrous" is not offered). */
    override suspend fun setSpeedMode(mode: Int) = withContext(Dispatchers.IO) { printCommand("print_speed", JSONObject().put("param", mode.coerceIn(1, 3).toString())) }

    override suspend fun setBedTemperature(t: Int) = withContext(Dispatchers.IO) { gcodeLine("M140 S$t") }
    override suspend fun setToolTemperature(tool: Int, t: Int) = withContext(Dispatchers.IO) { gcodeLine("M104 S$t") }

    /** The chamber light – also over the cloud. The printer reports the new state; the app checks it. */
    override suspend fun setLight(on: Boolean) = withContext(Dispatchers.IO) {
        if (!hasLight) throw UnsupportedException("Dieser Drucker meldet kein Licht, das sich schalten lässt.")
        ensureConnected()
        publish(JSONObject().put("system", JSONObject().put("sequence_id", nextSequence()).put("command", "ledctrl")
            .put("led_node", "chamber_light").put("led_mode", if (on) "on" else "off")
            .put("led_on_time", 500).put("led_off_time", 500).put("loop_times", 0).put("interval_time", 0)))
        repeat(30) {
            delay(200)
            if (synchronized(lock) { cached.lightOn } == on) return@withContext
            if (it == 10) pushAll()
        }
        throw PrinterException("Der Drucker hat das Licht nicht umgeschaltet.")
    }

    override suspend fun recentEvents(): List<PrinterEvent> = synchronized(lock) { events.toList() }

    override fun disconnect() {
        disposed = true
        session?.close()
        session = null
    }

    companion object {
        /** No message for this long while the app keeps asking: the printer is gone. */
        const val SILENCE_LIMIT_MS = 60_000L

        /** Why a Bambu printer may ignore the app (firmware with "authorization control", 2025). */
        const val AUTHORIZATION_HINT = "Bambu-Drucker mit aktueller Firmware nehmen Befehle anderer Apps nur im LAN-Modus mit eingeschaltetem Entwicklermodus an (Drucker: Einstellungen → WLAN → LAN-Modus, dann „Entwicklermodus“)."
        const val CLOUD_HINT = "Über die Bambu Cloud lässt Bambu anderen Apps nur das Licht schalten. Steuern geht im Heimnetz mit LAN-Modus und Entwicklermodus – oder mit Bambu Handy."
    }
}
