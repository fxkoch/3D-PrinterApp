package de.makerslice.app.printer

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/** Shared HTTP client (short timeouts: printers are in the home network). */
object Http {
    val client: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .writeTimeout(120, TimeUnit.SECONDS)
            .build()
    }

    suspend fun execute(request: Request, client: OkHttpClient = this.client): Pair<Int, ByteArray> =
        suspendCancellableCoroutine { cont ->
            val call = client.newCall(request)
            cont.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {
                    if (cont.isActive) cont.resumeWithException(UnreachableException(networkReason(e)))
                }

                override fun onResponse(call: Call, response: Response) {
                    response.use {
                        val body = runCatching { it.body.bytes() }.getOrDefault(ByteArray(0))
                        if (cont.isActive) cont.resume(it.code to body)
                    }
                }
            })
        }
}

/** Talks to Moonraker (Snapmaker U1, Kobra S1 with Rinkhals) on port 7125. */
class MoonrakerClient(override val connection: PrinterConnection) : PrinterDriver {
    private val base: HttpUrl? by lazy {
        var h = connection.host.trim()
        if (!h.startsWith("http://") && !h.startsWith("https://")) h = "http://$h"
        h.toHttpUrlOrNull()?.let { url ->
            val b = url.newBuilder().encodedPath("/")
            if (connection.explicitPort == null) b.port(7125)
            b.build()
        }
    }

    private fun url(pathAndQuery: String): HttpUrl {
        val b = base ?: throw PrinterException("Ungültige Drucker-Adresse.")
        return b.resolve(pathAndQuery) ?: throw PrinterException("Ungültige Drucker-Adresse.")
    }

    private fun request(pathAndQuery: String): Request.Builder {
        val r = Request.Builder().url(url(pathAndQuery))
        connection.apiKey?.takeIf { it.isNotEmpty() }?.let { r.header("X-Api-Key", it) }
        return r
    }

    private suspend fun send(request: Request, client: OkHttpClient = Http.client): JSONObject {
        val (code, body) = Http.execute(request, client)
        if (code !in 200..299) {
            val message = parseObject(body)?.optJSONObject("error")?.strOrNull("message") ?: "HTTP $code"
            throw RejectedException(code, "Drucker meldet Fehler $code: $message")
        }
        return parseObject(body) ?: throw PrinterException("Unerwartete Antwort vom Drucker.")
    }

    private suspend fun get(path: String) = send(request(path).get().build())
    private suspend fun post(path: String, timeoutSeconds: Long? = null): JSONObject {
        val client = timeoutSeconds?.let { Http.client.newBuilder().readTimeout(it, TimeUnit.SECONDS).build() } ?: Http.client
        return send(request(path).post(ByteArray(0).toRequestBody()).build(), client)
    }

    override suspend fun status(): PrinterStatus {
        val json = get("/printer/objects/query?" + PrinterStatus.queryObjects.joinToString("&"))
        val status = json.optJSONObject("result")?.optJSONObject("status") ?: throw PrinterException("Unerwartete Antwort vom Drucker.")
        return PrinterStatus.fromMoonraker(status)
    }

    override suspend fun upload(data: ByteArray, fileName: String, startPrint: Boolean) {
        PrintFileCheck.check(data, fileName, connection.printerModel)
        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("root", "gcodes")
            .addFormDataPart("print", if (startPrint) "true" else "false")
            .addFormDataPart("file", sanitize(fileName), data.toRequestBody("application/octet-stream".toMediaType()))
            .build()
        val client = Http.client.newBuilder().writeTimeout(600, TimeUnit.SECONDS).readTimeout(600, TimeUnit.SECONDS).build()
        send(request("/server/files/upload").post(body).build(), client)
    }

    override val listsFiles get() = true

    override suspend fun files(): List<RemoteFile> {
        val list = get("/server/files/list?root=gcodes").optJSONArray("result") ?: throw PrinterException("Unerwartete Antwort vom Drucker.")
        return list.objects().mapNotNull { o ->
            val path = o.strOrNull("path") ?: return@mapNotNull null
            RemoteFile(path, ((o.num("modified") ?: 0.0) * 1000).toLong(), (o.num("size") ?: 0.0).toLong())
        }.sortedByDescending { it.modified }
    }

    override suspend fun startFile(path: String) {
        post("/printer/print/start?filename=" + java.net.URLEncoder.encode(path, "UTF-8").replace("+", "%20"))
    }

    override suspend fun pause() { post("/printer/print/pause") }
    override suspend fun resume() { post("/printer/print/resume") }
    override suspend fun cancel() { post("/printer/print/cancel") }

    suspend fun runGCode(script: String, timeoutSeconds: Long = 10) {
        post("/printer/gcode/script?script=" + java.net.URLEncoder.encode(script, "UTF-8").replace("+", "%20"), timeoutSeconds)
    }

    override suspend fun setBedTemperature(t: Int) = runGCode("M140 S$t")
    override suspend fun setToolTemperature(tool: Int, t: Int) = runGCode("M104 T$tool S$t")

    override suspend fun setLight(on: Boolean) =
        // Klipper has no standard light object; the U1 exposes its cavity LED.
        runGCode(if (on) "SET_LED LED=cavity_led WHITE=1" else "SET_LED LED=cavity_led WHITE=0")

    override val speedControl get() = SpeedControl.Percent
    override suspend fun setSpeedPercent(percent: Int) =
        runGCode("M220 S${percent.coerceIn(SpeedControl.percentRange)}")
    override suspend fun setSpeedMode(mode: Int) = setSpeedPercent(SpeedControl.percentPresets[mode.coerceIn(1, 3) - 1].second)

    override suspend fun recentEvents(): List<PrinterEvent> {
        val store = get("/server/gcode_store?count=100").optJSONObject("result")?.optJSONArray("gcode_store") ?: return emptyList()
        return store.objects().mapNotNull { item ->
            val message = item.strOrNull("message") ?: return@mapNotNull null
            if (item.strOrNull("type") != "response") return@mapNotNull null
            val level = when {
                message.startsWith("!!") -> PrinterEvent.Level.Error
                message.lowercase().contains("warn") -> PrinterEvent.Level.Warning
                else -> PrinterEvent.Level.Info
            }
            PrinterEvent(((item.num("time") ?: 0.0) * 1000).toLong(), level, message.trim('!', '/', ' '), "Konsole")
        }
    }

    /**
     * Picture of the camera. The U1's own camera service only writes pictures while it is asked for them every few
     * seconds ("camera.start_monitor" over the websocket, as Snapmaker's apps do); other Moonraker printers list a webcam.
     */
    suspend fun cameraSnapshotUrl(): String? {
        val cams = runCatching { get("/server/webcams/list").optJSONObject("result")?.optJSONArray("webcams")?.objects() }.getOrNull()
        val cam = cams?.firstOrNull { it.optBoolean("enabled", true) }
        val snapshot = cam?.strOrNull("snapshot_url")?.takeIf { it.isNotEmpty() }
        val b = base ?: return null
        return when {
            snapshot == null -> b.resolve("/server/files/camera/monitor.jpg")?.toString()
            snapshot.startsWith("http") -> snapshot
            // Relative URLs are served by the web frontend on port 80.
            else -> b.newBuilder().port(80).build().resolve(snapshot)?.toString()
        }
    }

    suspend fun wakeCamera() = withContext(Dispatchers.IO) {
        val b = base ?: return@withContext
        val ws = b.newBuilder().encodedPath("/websocket").build().toString().replaceFirst("http", "ws")
        val socket = Http.client.newWebSocket(Request.Builder().url(ws).build(), object : WebSocketListener() {})
        socket.send("""{"jsonrpc":"2.0","id":1,"method":"camera.start_monitor","params":{"domain":"lan","interval":0}}""")
        Thread.sleep(400)
        socket.close(1000, null)
        Unit
    }

    companion object {
        fun sanitize(name: String): String {
            var cleaned = name.map { if (it.isLetterOrDigit() && it.code < 128 || it in "-_. ") it else '_' }.joinToString("")
            if (!cleaned.lowercase().endsWith(".gcode")) cleaned += ".gcode"
            return cleaned
        }
    }
}

private fun WebSocket.closeQuietly() = runCatching { close(1000, null) }
