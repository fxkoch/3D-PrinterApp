package de.makerslice.app.printer

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.security.SecureRandom
import java.security.cert.X509Certificate
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.SSLSocketFactory
import javax.net.ssl.X509TrustManager
import kotlin.concurrent.thread

/**
 * TLS for the printers' own servers: their certificates are self-signed and differ per printer, so they cannot be
 * verified. The connection stays encrypted; it is only used inside the home network (or a VPN into it).
 */
object PrinterTls {
    private val trustAll = object : X509TrustManager {
        override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {}
        override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {}
        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }

    val context: SSLContext by lazy {
        SSLContext.getInstance("TLS").apply { init(null, arrayOf(trustAll), SecureRandom()) }
    }

    val factory: SSLSocketFactory get() = context.socketFactory

    /**
     * Opens a TLS connection; [sessionPeerPort] lets a data connection reuse the session of another port (FTPS).
     * [verify]: check the certificate and host name like a browser (the Bambu Cloud – the printers themselves cannot be checked).
     */
    fun connect(host: String, port: Int, timeoutMs: Int = 8000, sessionPeerPort: Int = port, verify: Boolean = false): SSLSocket {
        val plain = Socket()
        try {
            plain.connect(InetSocketAddress(host, port), timeoutMs)
            plain.soTimeout = timeoutMs
            val f = if (verify) SSLSocketFactory.getDefault() as SSLSocketFactory else factory
            val tls = f.createSocket(plain, host, sessionPeerPort, true) as SSLSocket
            tls.startHandshake()
            if (verify && !HttpsURLConnection.getDefaultHostnameVerifier().verify(host, tls.session)) {
                tls.close()
                throw UnreachableException("Zertifikat passt nicht zu $host")
            }
            return tls
        } catch (e: UnreachableException) {
            runCatching { plain.close() }
            throw e
        } catch (e: Exception) {
            runCatching { plain.close() }
            throw UnreachableException(networkReason(e))
        }
    }
}

/** Minimal MQTT 3.1.1 (QoS 0/1) – enough for the Anycubic and Bambu brokers. */
object MqttCodec {
    sealed class Packet {
        data class ConnAck(val returnCode: Int) : Packet()
        data class SubAck(val packetId: Int) : Packet()
        class Publish(val topic: String, val payload: ByteArray, val qos: Int, val packetId: Int?) : Packet()
        data class PubAck(val packetId: Int) : Packet()
        data object PingResp : Packet()
        data class Other(val type: Int) : Packet()
    }

    fun connect(clientId: String, username: String?, password: String?, keepAlive: Int): ByteArray {
        val v = ByteArrayOutputStream()
        v.write(string("MQTT"))
        v.write(4)
        var flags = 0x02
        if (username != null) flags = flags or 0x80
        if (password != null) flags = flags or 0x40
        v.write(flags)
        v.write(keepAlive shr 8); v.write(keepAlive and 0xff)
        v.write(string(clientId))
        username?.let { v.write(string(it)) }
        password?.let { v.write(string(it)) }
        return packet(0x10, v.toByteArray())
    }

    fun subscribe(topic: String, packetId: Int, qos: Int = 0): ByteArray =
        packet(0x82, byteArrayOf((packetId shr 8).toByte(), (packetId and 0xff).toByte()) + string(topic) + byteArrayOf(qos.toByte()))

    fun publish(topic: String, payload: ByteArray): ByteArray = packet(0x30, string(topic) + payload)
    fun pubAck(packetId: Int): ByteArray = packet(0x40, byteArrayOf((packetId shr 8).toByte(), (packetId and 0xff).toByte()))
    val pingReq = byteArrayOf(0xC0.toByte(), 0)
    val disconnect = byteArrayOf(0xE0.toByte(), 0)

    fun string(s: String): ByteArray {
        val b = s.toByteArray(Charsets.UTF_8)
        return byteArrayOf((b.size shr 8).toByte(), (b.size and 0xff).toByte()) + b
    }

    fun packet(header: Int, body: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(header)
        var length = body.size
        do {
            var byte = length % 128
            length /= 128
            if (length > 0) byte = byte or 0x80
            out.write(byte)
        } while (length > 0)
        out.write(body)
        return out.toByteArray()
    }

    /** Reads one packet from the stream (blocking); null at the end of the stream. */
    fun read(input: InputStream): Packet? {
        val header = input.read()
        if (header < 0) return null
        var multiplier = 1
        var length = 0
        var count = 0
        while (true) {
            val b = input.read()
            if (b < 0) return null
            length += (b and 0x7f) * multiplier
            multiplier *= 128
            if (b and 0x80 == 0) break
            if (++count > 3) throw UnreachableException("Fehlerhaftes MQTT-Paket")
        }
        val body = ByteArray(length)
        var off = 0
        while (off < length) {
            val n = input.read(body, off, length - off)
            if (n < 0) return null
            off += n
        }
        return parse(header, body)
    }

    fun parse(header: Int, body: ByteArray): Packet = when (header shr 4) {
        2 -> Packet.ConnAck(if (body.size >= 2) body[1].toInt() and 0xff else 0xff)
        9 -> Packet.SubAck(if (body.size >= 2) ((body[0].toInt() and 0xff) shl 8) or (body[1].toInt() and 0xff) else 0)
        3 -> {
            val qos = (header shr 1) and 0x03
            if (body.size < 2) Packet.Other(3) else {
                val topicLength = ((body[0].toInt() and 0xff) shl 8) or (body[1].toInt() and 0xff)
                if (body.size < 2 + topicLength) Packet.Other(3) else {
                    val topic = String(body, 2, topicLength, Charsets.UTF_8)
                    var offset = 2 + topicLength
                    var id: Int? = null
                    if (qos > 0 && body.size >= offset + 2) {
                        id = ((body[offset].toInt() and 0xff) shl 8) or (body[offset + 1].toInt() and 0xff)
                        offset += 2
                    }
                    Packet.Publish(topic, body.copyOfRange(offset, body.size), qos, id)
                }
            }
        }
        4 -> Packet.PubAck(if (body.size >= 2) ((body[0].toInt() and 0xff) shl 8) or (body[1].toInt() and 0xff) else 0)
        13 -> Packet.PingResp
        else -> Packet.Other(header shr 4)
    }
}

/**
 * One MQTT connection over TLS with its own reader thread. Messages arrive in [onPublish] (on the reader thread);
 * [onClosed] is called once when the connection ends.
 */
class MqttSession(
    private val host: String,
    private val port: Int,
    private val verifyCertificate: Boolean = false,
    private val onPublish: (topic: String, payload: ByteArray) -> Unit,
    private val onClosed: (reason: String?) -> Unit,
) {
    @Volatile private var socket: SSLSocket? = null
    private var output: OutputStream? = null
    private val writeLock = Any()
    @Volatile private var closed = false
    private var packetId = 1

    val isOpen: Boolean get() = socket != null && !closed

    /** Connects and logs in; throws with a readable reason when the broker says no. */
    suspend fun open(clientId: String, username: String?, password: String?, rejected: (Int) -> String) {
        val connAck = CompletableDeferred<Int>()
        // Whatever goes wrong (also a cancelled poll): no socket or reader thread may stay behind.
        try { withContext(Dispatchers.IO) {
            val s = PrinterTls.connect(host, port, timeoutMs = 10_000, verify = verifyCertificate)
            // Pings go out every 30 s and are answered: 90 s without anything means the connection is dead.
            s.soTimeout = 90_000
            socket = s
            output = s.outputStream
            send(MqttCodec.connect(clientId, username, password, keepAlive = 60))
            thread(name = "mqtt-$host", isDaemon = true) { readLoop(s, connAck) }
            thread(name = "mqtt-ping-$host", isDaemon = true) {
                while (!closed && socket === s) {
                    try { Thread.sleep(30_000) } catch (_: InterruptedException) { break }
                    if (!closed && socket === s) runCatching { send(MqttCodec.pingReq) }
                }
            }
        } } catch (e: Throwable) {
            close()
            throw e
        }
        val code = try {
            withTimeout(12_000) { connAck.await() }
        } catch (e: kotlinx.coroutines.TimeoutCancellationException) {
            close()
            throw UnreachableException("Keine Antwort vom MQTT-Broker")
        } catch (e: Throwable) {
            close()
            throw e
        }
        if (code != 0) {
            close()
            throw RejectedException(code, rejected(code))
        }
    }

    private fun readLoop(s: SSLSocket, connAck: CompletableDeferred<Int>) {
        var reason: String? = null
        try {
            val input = s.inputStream.buffered()
            while (!closed) {
                when (val p = MqttCodec.read(input) ?: break) {
                    is MqttCodec.Packet.ConnAck -> connAck.complete(p.returnCode)
                    is MqttCodec.Packet.Publish -> {
                        if (p.qos > 0 && p.packetId != null) runCatching { send(MqttCodec.pubAck(p.packetId)) }
                        runCatching { onPublish(p.topic, p.payload) }
                    }
                    else -> {}
                }
            }
        } catch (e: Exception) {
            reason = e.message
        }
        connAck.complete(-1)
        if (!closed) {
            closed = true
            runCatching { s.close() }
            onClosed(reason)
        }
    }

    fun send(data: ByteArray) {
        synchronized(writeLock) {
            val out = output ?: throw UnreachableException("Nicht verbunden")
            out.write(data)
            out.flush()
        }
    }

    fun subscribe(topic: String) {
        val id = synchronized(writeLock) { packetId = if (packetId >= 65535) 1 else packetId + 1; packetId }
        send(MqttCodec.subscribe(topic, id))
    }

    fun publish(topic: String, payload: ByteArray) = send(MqttCodec.publish(topic, payload))

    fun close() {
        if (closed) return
        closed = true
        runCatching { send(MqttCodec.disconnect) }
        runCatching { socket?.close() }
        socket = null
    }
}

/** Readable German reason for a network error (instead of Java's English exception text). */
fun networkReason(e: Throwable): String = when (e) {
    is java.net.SocketTimeoutException -> "Zeitüberschreitung – ist der Drucker eingeschaltet?"
    is java.net.UnknownHostException -> "Adresse unbekannt – stimmt die IP-Adresse?"
    is java.net.ConnectException, is java.net.NoRouteToHostException -> "Keine Verbindung – Handy und Drucker im selben WLAN?"
    is javax.net.ssl.SSLException -> "Verschlüsselte Verbindung fehlgeschlagen (${e.message ?: "TLS"})"
    else -> e.message ?: e.javaClass.simpleName
}
