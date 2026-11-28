package de.makerslice.app.model

import android.content.Context
import de.makerslice.app.printer.PrinterConnection
import de.makerslice.app.printer.PrinterDriver
import de.makerslice.app.printer.PrinterEvent
import de.makerslice.app.printer.PrinterStatus
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.ConcurrentHashMap

/** The configured printers, their drivers and live status (one instance for the whole app). */
class PrinterManager(context: Context) {
    private val prefs = context.getSharedPreferences("makerslice", Context.MODE_PRIVATE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private val _printers = MutableStateFlow(PrinterConnection.listFromJson(prefs.getString("printers", null)))
    val printers: StateFlow<List<PrinterConnection>> = _printers.asStateFlow()

    private val _statuses = MutableStateFlow<Map<String, PrinterStatus>>(emptyMap())
    val statuses: StateFlow<Map<String, PrinterStatus>> = _statuses.asStateFlow()

    private val _errors = MutableStateFlow<Map<String, String>>(emptyMap())
    val errors: StateFlow<Map<String, String>> = _errors.asStateFlow()

    /** Printers reached at their address on the way (VPN/Tailscale) instead of the home address. */
    private val _remote = MutableStateFlow<Set<String>>(emptySet())
    val remote: StateFlow<Set<String>> = _remote.asStateFlow()

    private val _events = MutableStateFlow<List<PrinterEvent>>(emptyList())
    val events: StateFlow<List<PrinterEvent>> = _events.asStateFlow()

    /** The last command that failed – shown to the user (a failed command must never be silent). */
    private val _failure = MutableStateFlow<String?>(null)
    val failure: StateFlow<String?> = _failure.asStateFlow()
    fun clearFailure() { _failure.value = null }

    private val homeDrivers = ConcurrentHashMap<String, PrinterDriver>()
    private val remoteDrivers = ConcurrentHashMap<String, PrinterDriver>()
    private val lastHomeTry = ConcurrentHashMap<String, Long>()
    private val lastEventFetch = ConcurrentHashMap<String, Long>()
    private var pollJob: Job? = null

    fun log(level: PrinterEvent.Level, message: String, source: String) {
        _events.update { (listOf(PrinterEvent(level = level, message = message, source = source)) + it).take(500) }
    }

    fun printer(id: String) = _printers.value.firstOrNull { it.id == id }

    // MARK: Editing

    private fun save() = prefs.edit().putString("printers", PrinterConnection.listToJson(_printers.value)).apply()

    fun add(p: PrinterConnection) {
        _printers.update { it + p }
        save()
        restartPolling()
    }

    fun update(p: PrinterConnection) {
        _printers.update { list -> list.map { if (it.id == p.id) p else it } }
        forget(p.id)
        save()
        restartPolling()
    }

    fun remove(p: PrinterConnection) {
        _printers.update { list -> list.filterNot { it.id == p.id } }
        forget(p.id)
        save()
    }

    private fun forget(id: String) {
        homeDrivers.remove(id)?.disconnect()
        remoteDrivers.remove(id)?.disconnect()
        _statuses.update { it - id }
        _errors.update { it - id }
        _remote.update { it - id }
    }

    // MARK: Drivers

    /** The driver for the way the printer was reached last. */
    fun driver(p: PrinterConnection): PrinterDriver = driver(p, p.id in _remote.value && p.remote != null)

    private fun driver(p: PrinterConnection, remote: Boolean): PrinterDriver {
        val map = if (remote) remoteDrivers else homeDrivers
        val target = if (remote) p.remote ?: p else p
        map[p.id]?.let { if (it.connection == target) return it else it.disconnect() }
        return PrinterDriver.make(target).also { map[p.id] = it }
    }

    // MARK: Polling

    fun startPolling() {
        if (pollJob?.isActive == true) return
        pollJob = scope.launch {
            while (isActive) {
                refreshAll()
                val busy = _statuses.value.values.any { it.state == PrinterStatus.JobState.Printing }
                delay(if (busy) 2_000 else 5_000)
            }
        }
    }

    fun stopPolling() {
        pollJob?.cancel()
        pollJob = null
    }

    fun disconnectAll() {
        homeDrivers.values.forEach { it.disconnect() }
        remoteDrivers.values.forEach { it.disconnect() }
        homeDrivers.clear()
        remoteDrivers.clear()
    }

    private fun restartPolling() {
        stopPolling()
        startPolling()
    }

    /** All printers at the same time: one that does not answer must not hold up the others. */
    suspend fun refreshAll() {
        _printers.value.map { p -> scope.async { refresh(p) } }.awaitAll()
    }

    /** Asks the printer for its status – home address first, the address on the way when that fails. */
    suspend fun refresh(p: PrinterConnection) {
        val wasRemote = p.id in _remote.value
        val now = System.currentTimeMillis()
        // On the way: try the home address again once a minute.
        val order = when {
            p.remote == null -> listOf(false)
            wasRemote && now - (lastHomeTry[p.id] ?: 0) < 60_000 -> listOf(true, false)
            else -> listOf(false, true)
        }
        var lastError: Exception? = null
        for ((i, remote) in order.withIndex()) {
            if (!remote && wasRemote) lastHomeTry[p.id] = now
            val d = driver(p, remote)
            try {
                val status = withContext(Dispatchers.IO) { withTimeoutOrNull(20_000) { d.status() } }
                    ?: throw de.makerslice.app.printer.UnreachableException("Zeitüberschreitung")
                if (remote != wasRemote) {
                    log(PrinterEvent.Level.Info, if (remote) "Verbunden über die Adresse unterwegs (${p.remoteAddress})" else "Wieder im Heimnetz verbunden", p.name)
                    _remote.update { if (remote) it + p.id else it - p.id }
                }
                if (i > 0) (if (remote) homeDrivers else remoteDrivers).remove(p.id)?.disconnect()
                received(p, status, d)
                return
            } catch (e: Exception) {
                lastError = e
            }
        }
        lastError?.let { failed(p, it) }
    }

    private fun failed(p: PrinterConnection, e: Exception) {
        if (printer(p.id) == null) return
        val message = e.message ?: e.javaClass.simpleName
        if (_errors.value[p.id] == null) log(PrinterEvent.Level.Warning, "Nicht erreichbar: $message", p.name)
        _errors.update { it + (p.id to message) }
    }

    private suspend fun received(p: PrinterConnection, new: PrinterStatus, d: PrinterDriver) {
        if (printer(p.id) == null) return
        val old = _statuses.value[p.id]
        _statuses.update { it + (p.id to new) }
        if (_errors.value[p.id] != null) log(PrinterEvent.Level.Info, "Verbindung wiederhergestellt", p.name)
        _errors.update { it - p.id }
        if (old != null && old.state != new.state) {
            when (new.state) {
                PrinterStatus.JobState.Error -> log(PrinterEvent.Level.Error, "Druckfehler" + (new.stateMessage?.let { ": $it" } ?: ""), p.name)
                PrinterStatus.JobState.Complete -> log(PrinterEvent.Level.Info, "Druck fertig: ${new.fileName ?: ""}", p.name)
                PrinterStatus.JobState.Cancelled -> log(PrinterEvent.Level.Warning, "Druck abgebrochen", p.name)
                PrinterStatus.JobState.Paused -> log(PrinterEvent.Level.Warning, "Druck pausiert" + (new.stateMessage?.let { ": $it" } ?: ""), p.name)
                PrinterStatus.JobState.Printing -> log(PrinterEvent.Level.Info, "Druck läuft: ${new.fileName ?: ""}", p.name)
                else -> {}
            }
        }
        // Printer-side messages every 30 s.
        val now = System.currentTimeMillis()
        if (now - (lastEventFetch[p.id] ?: 0) > 30_000) {
            lastEventFetch[p.id] = now
            val fetched = runCatching { withContext(Dispatchers.IO) { d.recentEvents() } }.getOrDefault(emptyList())
            if (fetched.isNotEmpty()) {
                _events.update { current ->
                    val known = current.map { it.time to it.message }.toSet()
                    val fresh = fetched.filter { (it.time to it.message) !in known }.map { it.copy(source = "${p.name} · ${it.source}") }
                    (current + fresh).sortedByDescending { it.time }.take(500)
                }
            }
        }
    }

    /** Runs a printer command, logs it and refreshes the status; failures end up in [failure]. */
    fun perform(p: PrinterConnection, name: String, action: suspend (PrinterDriver) -> Unit, done: (Boolean) -> Unit = {}) {
        scope.launch {
            val ok = try {
                withContext(Dispatchers.IO) { action(driver(p)) }
                log(PrinterEvent.Level.Info, name, p.name)
                true
            } catch (e: Exception) {
                val message = e.message ?: e.javaClass.simpleName
                log(PrinterEvent.Level.Error, "$name fehlgeschlagen: $message", p.name)
                _failure.value = "$name fehlgeschlagen: $message"
                false
            }
            done(ok)
            refresh(p)
        }
    }

    companion object {
        @Volatile private var instance: PrinterManager? = null
        fun get(context: Context): PrinterManager =
            instance ?: synchronized(this) { instance ?: PrinterManager(context.applicationContext).also { instance = it } }

        /** UI tests: start from an empty app (no printers, no state). */
        fun resetForTests(context: Context) = synchronized(this) {
            instance?.let { it.stopPolling(); it.disconnectAll() }
            instance = null
            context.getSharedPreferences("makerslice", Context.MODE_PRIVATE).edit().clear().commit()
        }
    }
}
