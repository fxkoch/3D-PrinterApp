package de.makerslice.app.printer

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.abs

/**
 * Anycubic Kobra S1 (stock firmware) in LAN mode: MQTT over TLS for status and commands, HTTP for the upload.
 * Port of the iPhone app's AnycubicLANClient.
 */
class AnycubicLanClient(override val connection: PrinterConnection) : PrinterDriver {
    private val connectLock = Mutex()
    @Volatile private var session: MqttSession? = null
    @Volatile private var disposed = false
    /** Last message from the printer – a silent printer is reported as unreachable, not with an old status. */
    @Volatile private var lastMessageAt = 0L
    @Volatile private var credentials: AnycubicHandshake.Credentials? = null
    private val waiters = ConcurrentHashMap<String, CompletableDeferred<Pair<Int, String>>>()
    private val lock = Any()
    private var cached = PrinterStatus()
    @Volatile private var infoReceived = false
    @Volatile private var uploadUrl: String? = null
    @Volatile private var lastQuery = 0L
    private val events = ArrayDeque<PrinterEvent>()

    private fun log(level: PrinterEvent.Level, message: String) = synchronized(lock) {
        events.addLast(PrinterEvent(level = level, message = message, source = "Kobra S1"))
        while (events.size > 300) events.removeFirst()
    }

    private val snapshot: PrinterStatus get() = synchronized(lock) { cached }

    private suspend fun ensureConnected() = connectLock.withLock {
        if (session?.isOpen == true) return@withLock
        if (disposed) throw UnreachableException("Verbindung beendet")
        val creds = AnycubicHandshake.perform(connection.hostOnly)
        credentials = creds
        val s = MqttSession(creds.host, creds.port, onPublish = ::handleMessage) { reason ->
            failWaiters(reason ?: "Verbindung getrennt")
            log(PrinterEvent.Level.Warning, "Verbindung zum Drucker getrennt" + (reason?.let { ": $it" } ?: ""))
        }
        s.open("makerslice-" + UUID.randomUUID().toString().take(8), creds.username, creds.password) { "Der Drucker hat die Verbindung abgelehnt: MQTT-Code $it" }
        // disconnect() may have run while the connection was opened: then nothing may stay open.
        if (disposed) { s.close(); throw UnreachableException("Verbindung beendet") }
        session = s
        lastMessageAt = System.currentTimeMillis()
        s.subscribe("${AnycubicHandshake.TOPIC_PREFIX}/printer/public/${creds.modelId}/${creds.deviceId}/#")
        log(PrinterEvent.Level.Info, "Verbunden mit ${creds.modelName ?: "Anycubic-Drucker"}")
        queryAll()
    }

    private fun failWaiters(reason: String) {
        waiters.values.forEach { it.completeExceptionally(UnreachableException(reason)) }
        waiters.clear()
    }

    private fun handleMessage(topic: String, payload: ByteArray) {
        val json = parseObject(payload) ?: return
        lastMessageAt = System.currentTimeMillis()
        if (topic.endsWith("/response")) {
            val id = json.strOrNull("msgid") ?: return
            val code = json.num("code")?.toInt() ?: -1
            if (code != 0 && code != 200) log(PrinterEvent.Level.Warning, "Antwort des Druckers: " + String(payload).take(600))
            waiters.remove(id)?.complete(code to (json.strOrNull("msg") ?: ""))
            return
        }
        val parts = topic.split("/")
        if (parts.size < 2 || parts.last() != "report") return
        val type = parts[parts.size - 2]
        val data = json.optJSONObject("data") ?: JSONObject()
        json.num("code")?.let { if (it != 200.0 && it != 0.0) log(PrinterEvent.Level.Error, "$type: ${json.strOrNull("msg") ?: "Fehler"} (Code ${it.toInt()})") }
        if (json.strOrNull("state") == "failed") log(PrinterEvent.Level.Error, "$type: Befehl abgelehnt – ${json.strOrNull("msg") ?: ""}")
        synchronized(lock) {
            val before = cached.state
            cached = cached.applyAnycubic(type, data)
            if (type == "info") {
                infoReceived = true
                data.optJSONObject("urls")?.strOrNull("fileUploadurl")?.let { uploadUrl = it }
            }
            if (before != cached.state && before != PrinterStatus.JobState.Unknown) {
                events.addLast(PrinterEvent(level = if (cached.state == PrinterStatus.JobState.Error) PrinterEvent.Level.Error else PrinterEvent.Level.Info,
                    message = "Status: ${cached.state.displayName}", source = "Kobra S1"))
            }
        }
    }

    private fun topic(kind: String, type: String): String? {
        val c = credentials ?: return null
        return "${AnycubicHandshake.TOPIC_PREFIX}/$kind/printer/${c.modelId}/${c.deviceId}/$type"
    }

    private fun message(type: String, action: String, data: Any?, msgId: String) = JSONObject().apply {
        put("type", type); put("action", action); put("timestamp", System.currentTimeMillis()); put("msgid", msgId)
        put("data", data ?: JSONObject.NULL)
    }

    private fun publish(type: String, action: String, data: Any? = null) {
        val t = topic("web", type) ?: return
        runCatching { session?.publish(t, message(type, action, data, UUID.randomUUID().toString()).toString().toByteArray()) }
    }

    private fun queryAll() {
        lastQuery = System.currentTimeMillis()
        listOf("info", "tempature", "fan", "light").forEach { publish(it, "query") }
        publish("multiColorBox", "getInfo")
    }

    /** Publishes and waits for the printer's answer on /response. */
    private suspend fun commandResult(type: String, action: String, data: Any?, kind: String = "web"): Pair<Int, String> {
        ensureConnected()
        val id = UUID.randomUUID().toString()
        val waiter = CompletableDeferred<Pair<Int, String>>()
        waiters[id] = waiter
        val t = topic(kind, type) ?: throw UnreachableException("Nicht verbunden")
        withContext(Dispatchers.IO) { session?.publish(t, message(type, action, data, id).toString().toByteArray()) }
        return withTimeoutOrNull(10_000) { waiter.await() } ?: run {
            waiters.remove(id)
            throw UnreachableException("Keine Bestätigung vom Drucker")
        }
    }

    private suspend fun command(type: String, action: String, data: Any?) {
        val (code, msg) = commandResult(type, action, data)
        if (code != 0 && code != 200) {
            log(PrinterEvent.Level.Error, "$type/$action abgelehnt (Code $code${if (msg.isEmpty()) "" else ": $msg"})")
            throw RejectedException(code, "Befehl $action abgelehnt" + if (msg.isEmpty()) "" else " ($msg)")
        }
    }

    override suspend fun status(): PrinterStatus = withContext(Dispatchers.IO) {
        ensureConnected()
        if (System.currentTimeMillis() - lastMessageAt > 60_000) {
            disconnect()
            disposed = false
            throw UnreachableException("Der Drucker meldet sich nicht mehr – ausgeschaltet oder ohne WLAN?")
        }
        if (System.currentTimeMillis() - lastQuery > 10_000) queryAll()
        repeat(15) { if (!infoReceived) delay(100) }
        snapshot
    }

    private suspend fun requery(times: Int, waitMs: Long, done: (PrinterStatus) -> Boolean): Boolean {
        repeat(times) {
            queryAll()
            delay(waitMs)
            if (done(snapshot)) return true
        }
        return false
    }

    override val canUploadOnly get() = true

    override suspend fun upload(data: ByteArray, fileName: String, startPrint: Boolean) = withContext(Dispatchers.IO) {
        PrintFileCheck.check(data, fileName, connection.printerModel)
        ensureConnected()
        if (uploadUrl == null) {
            publish("info", "query")
            repeat(30) { if (uploadUrl == null) delay(100) }
        }
        val target = uploadUrl ?: throw PrinterException("Der Drucker hat keine Upload-Adresse gemeldet")
        // The printer reports its own IP; use the address it was reached under.
        val uri = java.net.URI(target)
        val url = java.net.URI(uri.scheme, uri.userInfo, connection.hostOnly, uri.port, uri.path, uri.query, uri.fragment).toString()
        val name = if (fileName.endsWith(".gcode")) fileName else "$fileName.gcode"
        val boundary = "------------------------" + UUID.randomUUID().toString().replace("-", "")
        val head = ("--$boundary\r\nContent-Disposition: form-data; name=\"filename\"\r\n\r\n$name\r\n" +
            "--$boundary\r\nContent-Disposition: form-data; name=\"gcode\"; filename=\"$name\"\r\nContent-Type: application/octet-stream\r\n\r\n").toByteArray()
        val tail = "\r\n--$boundary--\r\n".toByteArray()
        // Streamed: no extra copy of a large G-code in memory.
        val body = object : okhttp3.RequestBody() {
            override fun contentType() = "multipart/form-data; boundary=$boundary".toMediaType()
            override fun contentLength() = (head.size + data.size + tail.size).toLong()
            override fun writeTo(sink: okio.BufferedSink) { sink.write(head); sink.write(data); sink.write(tail) }
        }
        val request = Request.Builder().url(url)
            .header("User-Agent", "AnycubicSlicerNext/1.3.9.4")
            .header("X-File-Length", data.size.toString())
            .post(body)
            .build()
        val client = Http.client.newBuilder().writeTimeout(300, java.util.concurrent.TimeUnit.SECONDS).readTimeout(300, java.util.concurrent.TimeUnit.SECONDS).build()
        val (code, response) = Http.execute(request, client)
        if (code !in 200..299) {
            log(PrinterEvent.Level.Error, "Upload fehlgeschlagen")
            throw RejectedException(code, "Upload fehlgeschlagen (HTTP $code)")
        }
        parseObject(response)?.num("code")?.let { c ->
            if (c != 200.0 && c != 0.0) throw RejectedException(c.toInt(), parseObject(response)?.strOrNull("message") ?: "Upload abgelehnt")
        }
        log(PrinterEvent.Level.Info, "Datei $name hochgeladen (${data.size / 1024} KB)")
        if (!startPrint) return@withContext
        // The printer writes the file to its storage first; starting at once ends with "SD busy" (code 11535).
        delay(5_000)
        val start = AnycubicHandshake.startData(name, AnycubicHandshake.md5Hex(data), data.size)
        var attempt = 0
        while (true) {
            val (answer, msg) = commandResult("print", "start", start, kind = "slicer")
            var accepted = answer == 0 || answer == 200
            if (!accepted) {
                log(PrinterEvent.Level.Warning, "print/start: Antwortcode $answer – prüfe, ob der Druck trotzdem läuft")
                accepted = requery(20, 1000) { s -> s.state == PrinterStatus.JobState.Printing &&
                    ((s.fileName?.let { it.startsWith(name.substringBeforeLast('.')) } ?: false) || (s.tools.firstOrNull()?.target ?: 0.0) > 0 || s.bed.target > 0) }
            }
            if (accepted) {
                // The printer can accept the start and drop the job again a few seconds later.
                var seenPrinting = false
                var dropped = false
                for (second in 0 until 20) {
                    queryAll(); delay(1000)
                    val st = snapshot.state
                    if (st == PrinterStatus.JobState.Printing || st == PrinterStatus.JobState.Paused) seenPrinting = true
                    if (st in setOf(PrinterStatus.JobState.Standby, PrinterStatus.JobState.Error, PrinterStatus.JobState.Cancelled) && (seenPrinting || second >= 10)) { dropped = true; break }
                }
                if (!dropped) break
                log(PrinterEvent.Level.Error, "Der Drucker hat den Auftrag nach dem Start wieder verworfen")
                throw PrinterException("Der Drucker hat den Auftrag nach dem Start wieder verworfen (Datei hochgeladen). Meist ist die Datei noch nicht fertig gespeichert oder das Filament lässt sich nicht einziehen. Meldung am Drucker-Display lesen, dann erneut drucken.")
            }
            attempt++
            val busy = answer == 11535 || msg.lowercase().contains("busy")
            if (!busy || attempt >= 4) {
                throw RejectedException(answer, if (busy) "Der Drucker ist noch mit der Datei beschäftigt (Code $answer). Kurz warten und erneut drucken – die Datei ist hochgeladen."
                    else "Der Drucker hat den Start abgelehnt" + (if (msg.isEmpty()) "" else " ($msg)") + ". Läuft noch ein anderer Auftrag?")
            }
            log(PrinterEvent.Level.Info, "Drucker beschäftigt – neuer Startversuch in 6 s ($attempt/3)")
            delay(6_000)
        }
        log(PrinterEvent.Level.Info, "Druck von $name gestartet")
    }

    private fun taskData() = JSONObject().put("taskid", snapshot.taskId ?: "-1")

    override suspend fun pause() = withContext(Dispatchers.IO) { command("print", "pause", taskData()) }
    override suspend fun resume() = withContext(Dispatchers.IO) { command("print", "resume", taskData()) }

    /** "stop" (Kobra S1); while a job starts the printer may refuse it, then the older "cancel" is tried. */
    override suspend fun cancel() = withContext(Dispatchers.IO) {
        ensureConnected()
        val tasks = listOf(snapshot.taskId ?: "-1", "-1").distinct()
        var last = -1 to ""
        for (action in listOf("stop", "cancel")) {
            for (task in tasks) {
                last = commandResult("print", action, JSONObject().put("taskid", task))
                if (last.first == 0 || last.first == 200) {
                    if (requery(10, 800) { it.isIdle || !it.isActive }) return@withContext
                    log(PrinterEvent.Level.Warning, "Abbrechen: Der Drucker hat den Befehl angenommen, arbeitet aber weiter")
                }
            }
        }
        throw RejectedException(last.first, if (snapshot.isIdle) "Es läuft kein Auftrag, der Drucker ist im Leerlauf."
            else "Der Drucker hat das Abbrechen nicht angenommen (Code ${last.first}). Bitte am Drucker-Display abbrechen.")
    }

    override suspend fun setBedTemperature(t: Int) = preheat(bed = t, nozzle = null)
    override suspend fun setToolTemperature(tool: Int, t: Int) = preheat(bed = null, nozzle = t)

    /** In LAN mode the Kobra only takes temperatures as part of a job ("print/update"); idle it may ignore them. */
    private suspend fun preheat(bed: Int?, nozzle: Int?) = withContext(Dispatchers.IO) {
        val settings = JSONObject()
        bed?.let { settings.put("target_hotbed_temp", it) }
        nozzle?.let { settings.put("target_nozzle_temp", it) }
        command("print", "update", JSONObject().put("taskid", "-1").put("settings", settings))
        val ok = requery(6, 1000) { s ->
            (nozzle == null || abs((s.tools.firstOrNull()?.target ?: 0.0) - nozzle) < 1) && (bed == null || abs(s.bed.target - bed) < 1)
        }
        if (!ok) throw PrinterException("Der Drucker hat die Temperatur nicht übernommen. Der Kobra S1 nimmt im LAN-Modus Temperaturen nur während eines Drucks an – bitte am Drucker-Display vorheizen.")
    }

    override val speedControl get() = SpeedControl.Modes

    override suspend fun setSpeedMode(mode: Int) = withContext(Dispatchers.IO) {
        val m = mode.coerceIn(1, 3)
        if (!snapshot.isActive) throw UnsupportedException("Das Tempo lässt sich nur während eines Drucks ändern.")
        command("print", "update", JSONObject().put("taskid", "-1").put("settings", JSONObject().put("print_speed_mode", m)))
        if (!requery(5, 1000) { it.speedMode == m }) throw PrinterException("Der Drucker hat die Tempo-Stufe nicht übernommen. Bitte am Drucker-Display umstellen.")
    }

    override suspend fun setLight(on: Boolean) = withContext(Dispatchers.IO) {
        command("light", "control", JSONObject().put("type", 2).put("status", if (on) 1 else 0).put("brightness", if (on) 100 else 0))
    }

    /** Starts the camera so the stream URL (FLV over HTTP) delivers video. Does not touch the print. */
    suspend fun startCamera() = withContext(Dispatchers.IO) { command("video", "startCapture", null) }
    suspend fun stopCamera() = withContext(Dispatchers.IO) { command("video", "stopCapture", null) }

    /** Stops the camera only over a connection that is still open (never reconnects a driver that was let go). */
    fun stopCameraIfConnected() {
        if (session?.isOpen != true) return
        // Called when the camera view closes (main thread): the socket write goes to a background thread.
        kotlin.concurrent.thread(isDaemon = true) { publish("video", "stopCapture") }
    }

    override suspend fun recentEvents(): List<PrinterEvent> = synchronized(lock) { events.toList() }

    override fun disconnect() {
        disposed = true
        session?.close()
        session = null
    }
}
