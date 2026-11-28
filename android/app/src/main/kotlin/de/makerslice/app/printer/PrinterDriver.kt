package de.makerslice.app.printer

/** What the app can do with a printer; one implementation per connection kind. */
interface PrinterDriver {
    val connection: PrinterConnection

    suspend fun status(): PrinterStatus

    /** Sends a ready print file (G-code, or a Bambu .gcode.3mf) and starts it when [startPrint] is true. */
    suspend fun upload(data: ByteArray, fileName: String, startPrint: Boolean)

    suspend fun pause()
    suspend fun resume()
    suspend fun cancel()

    suspend fun setBedTemperature(t: Int)
    suspend fun setToolTemperature(tool: Int, t: Int)

    /** True when the app can only show the status (Bambu printer reached over the cloud). */
    val readOnly: Boolean get() = false

    /** False when the printer has no light the app can switch (Bambu A1). */
    val hasLight: Boolean get() = true
    suspend fun setLight(on: Boolean)

    val speedControl: SpeedControl get() = SpeedControl.None
    /** 1 silent, 2 standard, 3 sport. */
    suspend fun setSpeedMode(mode: Int): Unit = throw UnsupportedException("Dieser Drucker lässt das Tempo nicht vom Handy aus ändern.")
    suspend fun setSpeedPercent(percent: Int): Unit = throw UnsupportedException("Dieser Drucker lässt das Tempo nicht vom Handy aus ändern.")

    /** Files stored on the printer – only Moonraker lists them. */
    val listsFiles: Boolean get() = false
    suspend fun files(): List<RemoteFile> = emptyList()
    suspend fun startFile(path: String): Unit = throw UnsupportedException("Dieser Drucker startet keine gespeicherten Dateien über die App.")

    /** Whether [upload] can store a file without printing it right away. */
    val canUploadOnly: Boolean get() = true

    suspend fun recentEvents(): List<PrinterEvent> = emptyList()

    fun disconnect() {}

    companion object {
        fun make(connection: PrinterConnection): PrinterDriver = when (connection.kind) {
            ConnectionKind.Moonraker -> MoonrakerClient(connection)
            ConnectionKind.AnycubicLAN -> AnycubicLanClient(connection)
            ConnectionKind.BambuLAN -> BambuLanClient(connection)
        }
    }
}
