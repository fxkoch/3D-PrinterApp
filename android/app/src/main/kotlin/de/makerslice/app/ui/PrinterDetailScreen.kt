package de.makerslice.app.ui

import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.Upload
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import de.makerslice.app.model.PrinterManager
import de.makerslice.app.printer.PrinterConnection
import de.makerslice.app.printer.PrinterDriver
import de.makerslice.app.printer.PrinterStatus
import de.makerslice.app.printer.RemoteFile
import de.makerslice.app.printer.SpeedControl
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.roundToInt

/** A confirmation the user has to give before the app does something on the printer. */
private data class Confirm(val title: String, val text: String, val action: String, val destructive: Boolean = false, val run: () -> Unit)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PrinterDetailScreen(manager: PrinterManager, id: String, back: () -> Unit, edit: () -> Unit, openLog: () -> Unit) {
    val printers by manager.printers.collectAsStateWithLifecycle()
    val statuses by manager.statuses.collectAsStateWithLifecycle()
    val errors by manager.errors.collectAsStateWithLifecycle()
    val routes by manager.routes.collectAsStateWithLifecycle()
    val printer = printers.firstOrNull { it.id == id } ?: return
    val status = statuses[id]
    val error = errors[id]
    val route = routes[id]
    // Looked up each time (not remembered): after the app was in the background the old connection is gone.
    val driver = manager.driver(printer)
    val readOnly = driver.readOnly
    val busyMap by manager.busy.collectAsStateWithLifecycle()
    val busy = busyMap[id]
    var confirm by remember { mutableStateOf<Confirm?>(null) }
    var heater by remember { mutableStateOf<Pair<String, Int?>?>(null) }   // label, tool index (null = bed)
    var pickedFile by remember { mutableStateOf<Pair<String, ByteArray>?>(null) }
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        uri ?: return@rememberLauncherForActivityResult
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                try {
                    var name = "druck.gcode"
                    var size = -1L
                    context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
                        if (c.moveToFirst()) {
                            c.getString(0)?.let { name = it }
                            if (!c.isNull(1)) size = c.getLong(1)
                        }
                    }
                    // The file is sent from memory: refuse what this phone cannot hold (several copies while packing).
                    val limit = minOf(Runtime.getRuntime().maxMemory() / 4, 200L * 1024 * 1024)
                    if (size > limit) return@withContext Result.failure<Pair<String, ByteArray>>(Exception(
                        "„$name“ ist mit ${Format.size(size)} zu groß für dieses Handy (höchstens ${Format.size(limit)})."))
                    val bytes = context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                        ?: return@withContext Result.failure(Exception("„$name“ ließ sich nicht öffnen."))
                    if (bytes.isEmpty()) return@withContext Result.failure(Exception("„$name“ ist leer."))
                    Result.success(name to bytes)
                } catch (e: OutOfMemoryError) {
                    Result.failure(Exception("Die Datei ist zu groß für dieses Handy."))
                } catch (e: Exception) {
                    Result.failure(Exception("Die Datei ließ sich nicht lesen: ${e.message ?: e.javaClass.simpleName}"))
                }
            }
            result.onSuccess { pickedFile = it }.onFailure { manager.reportFailure(it.message ?: "Die Datei ließ sich nicht lesen.") }
        }
    }

    fun run(name: String, action: suspend (PrinterDriver) -> Unit) = manager.perform(printer, name, action)

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(printer.name, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = { IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Zurück") } },
                actions = {
                    IconButton(onClick = openLog) { Icon(Icons.AutoMirrored.Filled.List, "Protokoll") }
                    IconButton(onClick = edit, modifier = Modifier.testTag("editPrinter")) { Icon(Icons.Filled.Edit, "Bearbeiten") }
                },
            )
        },
    ) { padding ->
        LazyColumn(Modifier.fillMaxSize().padding(padding), contentPadding = PaddingValues(16.dp, 8.dp, 16.dp, 32.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            when {
                status == null && error == null -> item { Panel("Verbinde …") { LinearProgressIndicator(Modifier.fillMaxWidth()) } }
                error != null -> item {
                    Panel("Nicht erreichbar") {
                        Text(error, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.height(6.dp))
                        Text(offlineHint(printer), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.height(8.dp))
                        OutlinedButton(onClick = { scope.launch { manager.refresh(printer) } }) { Text("Erneut versuchen") }
                    }
                }
                else -> {
                    val s = status!!
                    item { JobPanel(printer, s, route?.label, busy, readOnly, onPause = {
                        confirm = Confirm("Druck pausieren?", "Der Drucker hält an und parkt den Druckkopf.", "Pausieren") { run("Pausieren") { it.pause() } }
                    }, onResume = {
                        confirm = Confirm("Druck fortsetzen?", "Der Drucker heizt bei Bedarf wieder auf und druckt weiter.", "Fortsetzen") { run("Fortsetzen") { it.resume() } }
                    }, onCancel = {
                        confirm = Confirm("Druck abbrechen?", "Der laufende Druck wird beendet. Das lässt sich nicht rückgängig machen.", "Abbrechen", destructive = true) {
                            run("Abbrechen") { it.cancel() }
                        }
                    }) }
                    if (readOnly) item {
                        Panel("Über die Bambu Cloud") {
                            Text("Die App zeigt den Status über dein Bambu-Konto – von überall, ohne Heimnetz. Schalten lässt Bambu dabei nur das Licht. Steuern und Drucke starten geht im Heimnetz (oder per Tailscale) mit LAN-Modus und Entwicklermodus – oder mit Bambu Handy.",
                                style = MaterialTheme.typography.bodySmall, modifier = Modifier.testTag("cloudInfo"))
                            Spacer(Modifier.height(8.dp))
                            OutlinedButton(onClick = { openBambuHandy(context) }, modifier = Modifier.testTag("openHandy")) { Text("Bambu Handy öffnen") }
                        }
                    } else if (s.needsAuthorization == true) item {
                        Panel("Bambu-Freigabe aktiv") {
                            Text("Dieser Drucker nimmt Befehle von MakerSlice erst an, wenn am Drucker der Entwicklermodus eingeschaltet ist (Einstellungen → WLAN → LAN-Modus, dann „Entwicklermodus“). Bis dahin zeigt die App den Status und schaltet das Licht; Drucken und Steuern gehen mit Bambu Handy.",
                                style = MaterialTheme.typography.bodySmall, modifier = Modifier.testTag("authorizationInfo"))
                            Spacer(Modifier.height(8.dp))
                            OutlinedButton(onClick = { openBambuHandy(context) }) { Text("Bambu Handy öffnen") }
                        }
                    }
                    item { CameraPanel(printer, driver, s) }
                    item {
                        Panel("Temperaturen") {
                            s.tools.forEachIndexed { i, t ->
                                HeaterRow(if (s.tools.size > 1) "Düse ${i + 1}" else "Düse", t, active = s.activeTool == i && s.tools.size > 1,
                                    onSet = if (readOnly || busy != null) null else ({ heater = (if (s.tools.size > 1) "Düse ${i + 1}" else "Düse") to i }))
                            }
                            HeaterRow("Bett", s.bed, onSet = if (readOnly || busy != null) null else ({ heater = "Bett" to null }))
                            s.chamber?.let { HeaterRow("Kammer", it, onSet = null) }
                        }
                    }
                    if (!readOnly && s.isActive && driver.speedControl != SpeedControl.None) item { SpeedPanel(driver, s) { name, a -> run(name, a) } }
                    if (driver.hasLight) item {
                        Card(Modifier.fillMaxWidth()) {
                            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                                Text("Beleuchtung", Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                                Switch(checked = s.lightOn ?: false, enabled = busy == null,
                                    onCheckedChange = { on -> run(if (on) "Licht an" else "Licht aus") { it.setLight(on) } })
                            }
                        }
                    }
                    if (s.filaments.isNotEmpty()) item { FilamentPanel(printer, s) }
                    if (!readOnly) item {
                        FilesPanel(printer, driver, s, onPick = { picker.launch(arrayOf("*/*")) }, onStart = { file ->
                            confirm = Confirm("„${file.path.substringAfterLast('/')}“ drucken?",
                                "Der Drucker heizt auf und beginnt sofort. Ist die Druckplatte leer und sauber?", "Drucken") {
                                run("Druck starten: ${file.path}") { it.startFile(file.path) }
                            }
                        })
                    }
                }
            }
        }
    }

    pickedFile?.let { (name, data) ->
        val canStart = status != null && error == null && !status.isActive
        AlertDialog(
            onDismissRequest = { pickedFile = null },
            title = { Text("„$name“ senden?") },
            text = {
                Text(buildString {
                    append("${Format.size(data.size.toLong())} an ${printer.name}. ")
                    if (canStart) append("Beim Drucken heizt der Drucker auf und beginnt sofort – ist die Druckplatte leer?")
                    else append("Der Drucker ist gerade beschäftigt oder nicht erreichbar; die Datei kann nur hochgeladen werden.")
                })
            },
            confirmButton = {
                if (canStart) TextButton(onClick = { pickedFile = null; run("Hochladen und drucken: $name") { it.upload(data, name, true) } },
                    modifier = Modifier.testTag("uploadAndPrint")) { Text("Hochladen und drucken") }
            },
            dismissButton = {
                Row {
                    if (driver.canUploadOnly) TextButton(onClick = { pickedFile = null; run("Hochladen: $name") { it.upload(data, name, false) } }) { Text("Nur hochladen") }
                    TextButton(onClick = { pickedFile = null }) { Text("Abbrechen") }
                }
            },
        )
    }

    heater?.let { (label, tool) ->
        TemperatureDialog(label, tool == null, printing = status?.isActive == true, onDismiss = { heater = null }) { value ->
            heater = null
            run(if (value == 0) "$label aus" else "$label auf $value °C") { d ->
                if (tool == null) d.setBedTemperature(value) else d.setToolTemperature(tool, value)
            }
        }
    }

    confirm?.let { c ->
        AlertDialog(
            onDismissRequest = { confirm = null },
            title = { Text(c.title) },
            text = { Text(c.text) },
            confirmButton = {
                TextButton(onClick = { confirm = null; c.run() }, modifier = Modifier.testTag("confirm"),
                    colors = if (c.destructive) ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error) else ButtonDefaults.textButtonColors()) {
                    Text(c.action)
                }
            },
            dismissButton = { TextButton(onClick = { confirm = null }) { Text("Zurück") } },
        )
    }
}

private fun offlineHint(p: PrinterConnection) = when (p.kind) {
    de.makerslice.app.printer.ConnectionKind.AnycubicLAN -> "Am Kobra S1: Einstellungen → Netzwerk → LAN-Modus einschalten. Handy und Drucker müssen im selben WLAN sein."
    de.makerslice.app.printer.ConnectionKind.BambuLAN -> "Am ${p.printerModel.shortName}: Einstellungen → WLAN → LAN-Modus einschalten und prüfen, dass Seriennummer und Zugangscode stimmen. Handy und Drucker müssen im selben WLAN sein."
    else -> "Prüfe, ob der Drucker eingeschaltet und im selben WLAN ist. Unterwegs: Tailscale einschalten."
}

@Composable
fun Panel(title: String, modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    Card(modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp)) {
            Text(title, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.height(10.dp))
            content()
        }
    }
}

@Composable
private fun JobPanel(p: PrinterConnection, s: PrinterStatus, routeLabel: String?, busy: String?, readOnly: Boolean, onPause: () -> Unit, onResume: () -> Unit, onCancel: () -> Unit) {
    Panel("Status") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(12.dp).background(s.state.color, CircleShape))
            Spacer(Modifier.width(8.dp))
            Text(s.state.displayName, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
            routeLabel?.let { Text(it, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary) }
        }
        s.stateMessage?.let {
            Spacer(Modifier.height(4.dp))
            Text(it, color = if (s.state == PrinterStatus.JobState.Error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodySmall)
        }
        if (s.isActive || s.state == PrinterStatus.JobState.Complete) {
            Spacer(Modifier.height(10.dp))
            Text(s.fileName ?: "", maxLines = 2, overflow = TextOverflow.Ellipsis)
            Spacer(Modifier.height(8.dp))
            LinearProgressIndicator(progress = { s.progress.toFloat().coerceIn(0f, 1f) }, modifier = Modifier.fillMaxWidth(), color = s.state.color)
            Spacer(Modifier.height(6.dp))
            Text(
                listOfNotNull(
                    "${(s.progress * 100).toInt()} %",
                    s.remainingSeconds?.let { "noch ${Format.duration(it)}" },
                    if (s.currentLayer != null && s.totalLayers != null && s.totalLayers > 0) "Schicht ${s.currentLayer} von ${s.totalLayers}" else null,
                ).joinToString(" · "),
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (s.isActive && !readOnly) {
            Spacer(Modifier.height(12.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (s.state == PrinterStatus.JobState.Paused) {
                    Button(onClick = onResume, enabled = busy == null, modifier = Modifier.testTag("resume")) {
                        Icon(Icons.Filled.PlayArrow, null); Spacer(Modifier.width(6.dp)); Text("Fortsetzen")
                    }
                } else {
                    Button(onClick = onPause, enabled = busy == null, modifier = Modifier.testTag("pause")) {
                        Icon(Icons.Filled.Pause, null); Spacer(Modifier.width(6.dp)); Text("Pausieren")
                    }
                }
                OutlinedButton(onClick = onCancel, enabled = busy == null, modifier = Modifier.testTag("cancel"),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error)) {
                    Icon(Icons.Filled.Stop, null); Spacer(Modifier.width(6.dp)); Text("Abbrechen")
                }
            }
        }
        busy?.let {
            Spacer(Modifier.height(10.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                Spacer(Modifier.width(8.dp))
                Text("$it …", style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

@Composable
private fun HeaterRow(label: String, h: PrinterStatus.Heater, active: Boolean = false, onSet: (() -> Unit)?) {
    Row(Modifier.fillMaxWidth().padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label + if (active) " (aktiv)" else "", Modifier.weight(1f))
        Text(Format.temperature(h.temperature, h.target), fontWeight = FontWeight.Medium,
            color = if (h.target > 0) Color(0xFFE5483C) else MaterialTheme.colorScheme.onSurface)
        if (onSet != null) TextButton(onClick = onSet, modifier = Modifier.testTag("set-$label")) { Text("Ändern") }
        else Spacer(Modifier.width(72.dp))
    }
}

@Composable
private fun TemperatureDialog(label: String, bed: Boolean, printing: Boolean, onDismiss: () -> Unit, onSet: (Int) -> Unit) {
    var text by remember { mutableStateOf("") }
    val presets = if (bed) listOf("PLA" to 60, "PETG" to 80, "ABS" to 100) else listOf("PLA" to 215, "PETG" to 240, "ABS" to 260)
    val max = if (bed) 110 else 300
    val value = text.toIntOrNull()
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("$label heizen") },
        text = {
            Column {
                Text(if (printing) "Es läuft ein Druck: Eine falsche Temperatur kann ihn verderben. Ausschalten ist hier nicht möglich – dafür den Druck abbrechen."
                    else "Der Drucker heizt sofort auf das Ziel. Nichts Brennbares in der Nähe lassen.",
                    style = MaterialTheme.typography.bodySmall, color = if (printing) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface)
                Spacer(Modifier.height(10.dp))
                OutlinedTextField(text, { text = it.filter(Char::isDigit).take(3) }, label = { Text("Ziel in °C") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.testTag("temperatureField"))
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    presets.forEach { (name, t) -> OutlinedButton(onClick = { text = t.toString() }, contentPadding = PaddingValues(horizontal = 10.dp)) { Text("$name $t") } }
                }
            }
        },
        confirmButton = {
            // While printing nothing may be switched off: bed at least 30 °C, nozzle at least 150 °C.
            val min = when { !printing -> 0; bed -> 30; else -> 150 }
            TextButton(onClick = { value?.let(onSet) }, enabled = value != null && value in min..max) {
                Text(if (value == 0) "Ausschalten" else "Heizen")
            }
        },
        dismissButton = {
            Row {
                if (!printing) TextButton(onClick = { onSet(0) }) { Text("Aus") }
                TextButton(onClick = onDismiss) { Text("Abbrechen") }
            }
        },
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SpeedPanel(driver: PrinterDriver, s: PrinterStatus, run: (String, suspend (PrinterDriver) -> Unit) -> Unit) {
    Panel("Tempo") {
        if (driver.speedControl == SpeedControl.Modes) {
            SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                (1..3).forEach { mode ->
                    SegmentedButton(selected = s.speedMode == mode, onClick = { run("Tempo: ${SpeedControl.modeNames[mode]}") { it.setSpeedMode(mode) } },
                        shape = SegmentedButtonDefaults.itemShape(mode - 1, 3)) { Text(SpeedControl.modeNames[mode]) }
                }
            }
        } else {
            var value by remember(s.speedPercent) { mutableFloatStateOf((s.speedPercent ?: 100.0).toFloat()) }
            Text("${value.roundToInt()} % der geslicten Geschwindigkeit")
            Slider(value = value, onValueChange = { value = it }, valueRange = SpeedControl.percentRange.first.toFloat()..SpeedControl.percentRange.last.toFloat(),
                steps = (SpeedControl.percentRange.last - SpeedControl.percentRange.first) / 5 - 1,
                onValueChangeFinished = { val p = value.roundToInt(); run("Tempo: $p %") { it.setSpeedPercent(p) } })
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun FilamentPanel(p: PrinterConnection, s: PrinterStatus) {
    val title = when {
        s.ace != null -> "ACE Pro (multiACE)"
        p.printerModel == de.makerslice.app.printer.PrinterModel.KobraS1 -> "ACE Pro"
        p.printerModel == de.makerslice.app.printer.PrinterModel.BambuP1S -> "AMS"
        p.printerModel == de.makerslice.app.printer.PrinterModel.BambuA1 -> "AMS lite"
        else -> "Filament"
    }
    Panel(title) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            s.filaments.take(8).forEachIndexed { i, f ->
                val active = s.filamentBox?.activeSlot == i
                Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.width(72.dp)) {
                    Box(Modifier.size(34.dp).background(f.color?.let(::parseColor) ?: MaterialTheme.colorScheme.surfaceVariant, CircleShape)
                        .border(if (active) 3.dp else 1.dp, if (active) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outline, CircleShape))
                    Spacer(Modifier.height(4.dp))
                    Text("${i + 1}", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(if (f.present) f.type ?: "?" else "leer", style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }
        s.filamentBox?.humidity?.let {
            Spacer(Modifier.height(8.dp))
            Text("Feuchte ${it.roundToInt()} %" + (if (s.filamentBox.drying) " · trocknet" else ""), style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

fun parseColor(hex: String): Color? = runCatching { Color(android.graphics.Color.parseColor(if (hex.startsWith("#")) hex.take(7) else "#" + hex.take(6))) }.getOrNull()

@Composable
private fun FilesPanel(p: PrinterConnection, driver: PrinterDriver, s: PrinterStatus, onPick: () -> Unit, onStart: (RemoteFile) -> Unit) {
    var files by remember { mutableStateOf<List<RemoteFile>?>(null) }
    LaunchedEffect(p.id, driver) {
        if (driver.listsFiles) files = runCatching { withContext(Dispatchers.IO) { driver.files() } }.getOrNull()
    }
    Panel("Druckdateien") {
        Button(onClick = onPick, modifier = Modifier.fillMaxWidth().testTag("sendFile")) {
            Icon(Icons.Filled.Upload, null); Spacer(Modifier.width(8.dp)); Text("Datei vom Handy senden")
        }
        Spacer(Modifier.height(6.dp))
        Text(
            if (p.printerModel.isBambu) "G-Code oder eine in Bambu Studio „gesliced exportierte“ .gcode.3mf. Filament n aus dem Slicer kommt aus AMS-Slot n (ohne AMS: externe Spule)."
            else "Fertig geslicte G-Code-Datei, z. B. aus OrcaSlicer oder Anycubic Slicer Next.",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        val list = files
        if (driver.listsFiles && list != null) {
            Spacer(Modifier.height(12.dp))
            Text("Auf dem Drucker", style = MaterialTheme.typography.labelLarge)
            if (list.isEmpty()) Text("Keine Dateien.", color = MaterialTheme.colorScheme.onSurfaceVariant)
            list.take(15).forEach { f ->
                HorizontalDivider(Modifier.padding(vertical = 6.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(f.path.substringAfterLast('/'), maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Text("${Format.size(f.size)} · ${Format.time(f.modified)}", style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    TextButton(onClick = { onStart(f) }, enabled = !s.isActive) { Text("Drucken") }
                }
            }
        }
    }
}

/** Bambu's own app (package from the Play Store); without it the Play Store page. */
fun openBambuHandy(context: android.content.Context) {
    val pkg = "bbl.intl.bambulab.com"
    val launch = context.packageManager.getLaunchIntentForPackage(pkg)
    val intent = launch ?: android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse("https://play.google.com/store/apps/details?id=$pkg"))
    runCatching { context.startActivity(intent.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)) }
}
