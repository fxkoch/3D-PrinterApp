package de.makerslice.app.printer

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import java.io.DataInputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Camera of the Bambu P1S and A1: JPEG pictures over TLS on port 6000 (user "bblp", the access code), as documented by
 * the community (OpenBambuAPI, ha-bambulab). Only in the home network or through a VPN into it – Bambu gives other apps
 * no camera over the cloud. Works also when the printer is not in LAN-only mode.
 */
data class BambuCamera(private val host: String, private val accessCode: String, private val port: Int = 6000) {
    /** Login packet: 16-byte header (0x40, 0x3000, 0, 0) and user name and access code, 32 bytes each. */
    fun authPacket(): ByteArray {
        val b = ByteBuffer.allocate(80).order(ByteOrder.LITTLE_ENDIAN)
        b.putInt(0x40).putInt(0x3000).putInt(0).putInt(0)
        b.put("bblp".toByteArray().copyOf(32))
        b.put(accessCode.toByteArray().copyOf(32))
        return b.array()
    }

    /** Pictures as they come (about one per second); ends with an exception when the connection breaks. */
    fun frames(): Flow<ByteArray> = flow {
        val socket = PrinterTls.connect(host, port, timeoutMs = 8_000)
        try {
            socket.soTimeout = 15_000
            socket.outputStream.apply { write(authPacket()); flush() }
            val input = DataInputStream(socket.inputStream.buffered())
            val header = ByteArray(16)
            while (true) {
                currentCoroutineContext().ensureActive()
                input.readFully(header)
                val size = ByteBuffer.wrap(header, 0, 4).order(ByteOrder.LITTLE_ENDIAN).int
                if (size <= 0 || size > 8_000_000) throw UnreachableException("Unerwartete Daten von der Kamera")
                val jpeg = ByteArray(size)
                input.readFully(jpeg)
                if (jpeg.size > 2 && jpeg[0] == 0xFF.toByte() && jpeg[1] == 0xD8.toByte()) emit(jpeg)
            }
        } finally {
            runCatching { socket.close() }
        }
    }.flowOn(Dispatchers.IO)
}
