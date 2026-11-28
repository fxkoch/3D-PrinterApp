package de.makerslice.app.printer

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import okhttp3.Request
import java.net.InetSocketAddress
import java.net.Socket
import java.util.concurrent.TimeUnit

/** A printer found in the home network. */
data class DiscoveredPrinter(
    val name: String,
    val host: String,
    val kind: ConnectionKind,
    val modelText: String,
    val note: String? = null,
) {
    val suggestedModel: PrinterModel
        get() = when (kind) {
            ConnectionKind.AnycubicLAN -> PrinterModel.KobraS1
            ConnectionKind.BambuLAN -> PrinterModel.BambuP1S
            ConnectionKind.Moonraker -> if (modelText.lowercase().contains("kobra")) PrinterModel.KobraS1 else PrinterModel.SnapmakerU1
        }
}

/** Asks every address of the home network for the printers' well-known ports (no IP needed from the user). */
object NetworkScanner {
    private val quick = Http.client.newBuilder()
        .connectTimeout(1500, TimeUnit.MILLISECONDS).readTimeout(2500, TimeUnit.MILLISECONDS).build()

    fun tcpOpen(host: String, port: Int, timeoutMs: Int): Boolean = try {
        Socket().use { it.connect(InetSocketAddress(host, port), timeoutMs); true }
    } catch (_: Exception) { false }

    /** All host addresses of an IPv4 network (at most 1022, e.g. a /22). */
    fun hosts(address: String, prefixLength: Int): List<String> {
        val parts = address.split(".").mapNotNull { it.toIntOrNull() }
        if (parts.size != 4) return emptyList()
        val ip = parts.fold(0L) { acc, p -> (acc shl 8) or p.toLong() }
        val prefix = prefixLength.coerceIn(22, 30)
        val mask = (0xFFFFFFFFL shl (32 - prefix)) and 0xFFFFFFFFL
        val network = ip and mask
        val count = 1L shl (32 - prefix)
        return (1 until count - 1).map { network + it }.filter { it != ip }.map { v ->
            listOf(24, 16, 8, 0).joinToString(".") { ((v shr it) and 255).toString() }
        }
    }

    suspend fun scan(address: String, prefixLength: Int, onProgress: (Double) -> Unit = {}): List<DiscoveredPrinter> =
        withContext(Dispatchers.IO) {
            val all = hosts(address, prefixLength)
            val gate = Semaphore(64)
            var done = 0
            coroutineScope {
                all.map { host ->
                    async {
                        gate.withPermit {
                            val found = probe(host)
                            synchronized(this@NetworkScanner) { done++; onProgress(done.toDouble() / all.size) }
                            found
                        }
                    }
                }.awaitAll().filterNotNull()
            }
        }

    /** What answers at [host]: Anycubic LAN, Moonraker or Bambu (MQTT 8883 + FTPS 990). */
    suspend fun probe(host: String, timeoutMs: Int = 700): DiscoveredPrinter? {
        val kobra = tcpOpen(host, AnycubicHandshake.DISCOVERY_PORT, timeoutMs)
        val moonraker = tcpOpen(host, 7125, timeoutMs)
        val bambu = tcpOpen(host, 8883, timeoutMs)
        if (kobra) {
            val info = runCatching { parseObject(Http.execute(Request.Builder().url("http://$host:${AnycubicHandshake.DISCOVERY_PORT}/info").build(), quick).second) }.getOrNull()
            if (info != null && (info.has("modelName") || info.has("deviceType"))) {
                val model = info.strOrNull("modelName") ?: "Anycubic"
                return DiscoveredPrinter(info.strOrNull("deviceName") ?: model, host, ConnectionKind.AnycubicLAN, model,
                    if (info.strOrNull("ctrlType") == "cloud") "LAN-Modus ist am Drucker ausgeschaltet (Einstellungen → Netzwerk)." else null)
            }
        }
        if (moonraker) {
            val server = runCatching { parseObject(Http.execute(Request.Builder().url("http://$host:7125/server/info").build(), quick).second) }.getOrNull()
            if (server?.has("result") == true) {
                val info = runCatching { parseObject(Http.execute(Request.Builder().url("http://$host:7125/printer/info").build(), quick).second) }.getOrNull()
                val name = info?.optJSONObject("result")?.strOrNull("hostname")?.takeIf { it.isNotEmpty() } ?: host
                return DiscoveredPrinter(name, host, ConnectionKind.Moonraker, name)
            }
        }
        if (bambu && tcpOpen(host, 990, timeoutMs)) {
            return DiscoveredPrinter("Bambu Lab ($host)", host, ConnectionKind.BambuLAN, "Bambu Lab",
                "Seriennummer (Typenschild) und Zugangscode (Drucker-Display) eintragen.")
        }
        return null
    }
}
