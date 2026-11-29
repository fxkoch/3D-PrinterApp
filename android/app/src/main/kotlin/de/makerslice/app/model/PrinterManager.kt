package de.makerslice.app.model

import android.content.Context
import de.makerslice.app.printer.BambuCloud
import de.makerslice.app.printer.BambuLanClient
import de.makerslice.app.printer.ConnectionKind
import de.makerslice.app.printer.NetworkScanner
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

/** How a printer is reached. */
enum class Route(val label: String?) {
    Home(null),
    /** Its address on the way (VPN/Tailscale). */
    Remote("unterwegs"),
    /** The Bambu Cloud (status only). */
    Cloud("über Bambu Cloud"),
}

/** The configured printers, their drivers and live status (one instance for the whole app). */
class PrinterManager(context: Context) {
    private val appContext = context.applicationContext
    private val prefs = context.getSharedPreferences("makerslice", Context.MODE_PRIVATE)
    /** True while a screen of the app is visible (it polls itself then; the background check skips). */
    val inForeground: Boolean get() = startedScreens.get() > 0
    private val startedScreens = java.util.concurrent.atomic.AtomicInteger()

    /** A screen came to the front: poll. Counted, so a second screen (notification tap) does not stop the first one's polling. */
    fun screenStarted() {
        startedScreens.incrementAndGet()
        startPolling()
    }

    /** A screen went to the background: when none is left, stop polling and close the connections. */
    fun screenStopped() {
        if (startedScreens.decrementAndGet() <= 0) {
            startedScreens.set(0)
            stopPolling()
            disconnectAll()
        }
    }
    val bambu = BambuAccountStore(context)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private val _printers = MutableStateFlow(PrinterConnection.listFromJson(prefs.getString("printers", null)))
    val printers: StateFlow<List<PrinterConnection>> = _printers.asStateFlow()

    private val _statuses = MutableStateFlow<Map<String, PrinterStatus>>(emptyMap())
    val statuses: StateFlow<Map<String, PrinterStatus>> = _statuses.asStateFlow()

    private val _errors = MutableStateFlow<Map<String, String>>(emptyMap())
    val errors: StateFlow<Map<String, String>> = _errors.asStateFlow()

    /** How each printer was reached last (missing = home network). */
    private val _routes = MutableStateFlow<Map<String, Route>>(emptyMap())
    val routes: StateFlow<Map<String, Route>> = _routes.asStateFlow()

    private val _events = MutableStateFlow<List<PrinterEvent>>(emptyList())
    val events: StateFlow<List<PrinterEvent>> = _events.asStateFlow()

    /** The last command that failed – shown to the user (a failed command must never be silent). */
    private val _failure = MutableStateFlow<String?>(null)
    val failure: StateFlow<String?> = _failure.asStateFlow()
    fun clearFailure() { _failure.value = null }
    fun reportFailure(message: String) { _failure.value = message }

    /** Commands under way per printer (name shown in the UI) – kept here, so leaving the screen does not lose them. */
    private val _busy = MutableStateFlow<Map<String, String>>(emptyMap())
    val busy: StateFlow<Map<String, String>> = _busy.asStateFlow()
    private val inFlight = java.util.concurrent.atomic.AtomicInteger()
    @Volatile private var disconnectWhenIdle = false

    private val drivers = Route.entries.associateWith { ConcurrentHashMap<String, PrinterDriver>() }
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
        prefs.edit().remove("state-${p.id}").apply()
        save()
        restartPolling()
    }

    private fun forget(id: String) {
        drivers.values.forEach { it.remove(id)?.disconnect() }
        _statuses.update { it - id }
        _errors.update { it - id }
        _routes.update { it - id }
    }

    // MARK: Drivers

    /** The ways a printer can be reached: its address at home, on the way, and – Bambu with an account – the cloud. */
    fun availableRoutes(p: PrinterConnection): List<Route> = buildList {
        if (p.host.isNotBlank()) add(Route.Home)
        if (p.remote != null) add(Route.Remote)
        val account = bambu.account.value
        if (p.kind == ConnectionKind.BambuLAN && account != null && !account.expired && !p.serial.isNullOrBlank()) add(Route.Cloud)
    }

    fun route(p: PrinterConnection): Route = _routes.value[p.id] ?: availableRoutes(p).firstOrNull() ?: Route.Home

    /** The driver for the way the printer was reached last. */
    fun driver(p: PrinterConnection): PrinterDriver = driver(p, route(p))

    private fun driver(p: PrinterConnection, route: Route): PrinterDriver {
        val map = drivers.getValue(route)
        val account = bambu.account.value
        val target = if (route == Route.Remote) p.remote ?: p else p
        map[p.id]?.let { d ->
            val sameCloud = route != Route.Cloud || (d as? BambuLanClient)?.cloud == account?.let(BambuCloud::broker)
            if (d.connection == target && sameCloud) return d else d.disconnect()
        }
        val d = if (route == Route.Cloud && account != null) BambuLanClient(p, BambuCloud.broker(account)) else PrinterDriver.make(target)
        return d.also { map[p.id] = it }
    }

    // MARK: Polling

    /** One loop per printer: a printer that does not answer does not hold up the others. */
    fun startPolling() {
        if (pollJob?.isActive == true) return
        pollJob = scope.launch {
            for (p in _printers.value) {
                launch {
                    while (isActive) {
                        refresh(p)
                        delay(if (_statuses.value[p.id]?.state == PrinterStatus.JobState.Printing) 2_000 else 5_000)
                    }
                }
            }
        }
    }

    fun stopPolling() {
        pollJob?.cancel()
        pollJob = null
    }

    /** Closes every connection – later, when a command is still under way (an upload must not be cut off). */
    fun disconnectAll() {
        if (inFlight.get() > 0) { disconnectWhenIdle = true; return }
        disconnectWhenIdle = false
        drivers.values.forEach { map -> map.values.forEach { it.disconnect() }; map.clear() }
    }

    /** After logging in or out of the Bambu account: connect anew. */
    fun accountChanged() {
        drivers.getValue(Route.Cloud).values.forEach { it.disconnect() }
        drivers.getValue(Route.Cloud).clear()
        _routes.update { routes -> routes.filterValues { it != Route.Cloud } }
        restartPolling()
    }

    private fun restartPolling() {
        stopPolling()
        startPolling()
    }

    /** All printers at the same time (background check); cancelling the caller cancels them too. */
    suspend fun refreshAll() = kotlinx.coroutines.coroutineScope {
        _printers.value.map { p -> async { refresh(p) } }.awaitAll()
        Unit
    }

    /**
     * Asks the printer for its status: home address first, then the address on the way, then (Bambu) the cloud. The way
     * that worked is kept; while away the home address is tried again once a minute (a quick knock first, so a missing
     * home network does not cost a full timeout).
     */
    suspend fun refresh(p: PrinterConnection) {
        val available = availableRoutes(p)
        if (available.isEmpty()) {
            failed(p, Exception(if (p.kind == ConnectionKind.BambuLAN) "Keine Adresse – im Heimnetz die IP eintragen oder unter Einstellungen beim Bambu-Konto anmelden." else "Keine Adresse eingetragen."))
            return
        }
        val last = _routes.value[p.id] ?: Route.Home
        val now = System.currentTimeMillis()
        val order = if (last != Route.Home && last in available && now - (lastHomeTry[p.id] ?: 0) < 60_000) {
            listOf(last) + (available - last)
        } else available
        var lastError: Exception? = null
        for (route in order) {
            if (route == Route.Home && last != Route.Home) {
                lastHomeTry[p.id] = now
                val port = p.explicitPort ?: when (p.kind) { ConnectionKind.Moonraker -> 7125; ConnectionKind.AnycubicLAN -> 18910; ConnectionKind.BambuLAN -> 8883 }
                if (!withContext(Dispatchers.IO) { NetworkScanner.tcpOpen(p.hostOnly, port, 1500) }) continue
            }
            val d = driver(p, route)
            try {
                val status = withContext(Dispatchers.IO) { withTimeoutOrNull(20_000) { d.status() } }
                    ?: throw de.makerslice.app.printer.UnreachableException("Zeitüberschreitung")
                if (route != last) {
                    log(PrinterEvent.Level.Info, when (route) {
                        Route.Remote -> "Verbunden über die Adresse unterwegs (${p.remoteAddress})"
                        Route.Cloud -> "Verbunden über die Bambu Cloud (nur Status)"
                        Route.Home -> "Wieder im Heimnetz verbunden"
                    }, p.name)
                    _routes.update { if (route == Route.Home) it - p.id else it + (p.id to route) }
                }
                // The ways that did not work are closed (a live MQTT connection would keep retrying).
                Route.entries.filter { it != route }.forEach { drivers.getValue(it).remove(p.id)?.disconnect() }
                received(p, status, d)
                return
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                lastError = e
                // The cloud refused the login (token revoked or expired early): ask for a new login.
                if (route == Route.Cloud && e is de.makerslice.app.printer.RejectedException && (e.code == 4 || e.code == 5)) bambu.markExpired()
            }
        }
        failed(p, lastError ?: Exception("Im Heimnetz nicht erreichbar"))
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
        // Notification: the last known state is kept across app starts, so the background check sees changes too.
        val known = synchronized(prefs) {
            val last = prefs.getString("state-${p.id}", null)?.let(PrinterStatus.JobState::from)
            if (new.state != PrinterStatus.JobState.Unknown && last != new.state) prefs.edit().putString("state-${p.id}", new.state.raw).apply()
            last
        }
        if (new.state != PrinterStatus.JobState.Unknown) {
            Notifier.message(known, new, new.fileName ?: old?.fileName)?.let { (title, text) -> Notifier.post(appContext, p, title, text) }
        }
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
        inFlight.incrementAndGet()
        _busy.update { it + (p.id to name) }
        scope.launch {
            val ok = try {
                withContext(Dispatchers.IO) { action(driver(p)) }
                log(PrinterEvent.Level.Info, name, p.name)
                true
            } catch (e: Throwable) {
                // Also OutOfMemoryError (a huge file): an error message instead of a crash.
                val message = if (e is OutOfMemoryError) "Die Datei ist zu groß für dieses Handy." else e.message ?: e.javaClass.simpleName
                log(PrinterEvent.Level.Error, "$name fehlgeschlagen: $message", p.name)
                _failure.value = "$name fehlgeschlagen: $message"
                false
            } finally {
                _busy.update { it - p.id }
                if (inFlight.decrementAndGet() == 0 && disconnectWhenIdle && !inForeground) disconnectAll()
            }
            done(ok)
            if (inForeground) refresh(p)
        }
    }

    companion object {
        @Volatile private var instance: PrinterManager? = null
        fun get(context: Context): PrinterManager =
            instance ?: synchronized(this) { instance ?: PrinterManager(context.applicationContext).also { instance = it } }

        /** UI tests: start from an empty app (no printers, no account, no state). */
        fun resetForTests(context: Context) = synchronized(this) {
            instance?.let { it.stopPolling(); it.disconnectAll() }
            instance = null
            context.getSharedPreferences("makerslice", Context.MODE_PRIVATE).edit().clear().commit()
            context.getSharedPreferences("bambu", Context.MODE_PRIVATE).edit().clear().commit()
        }
    }
}
