package de.makerslice.app.ui

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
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
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Print
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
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
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableDoubleStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import de.makerslice.app.model.PrinterManager
import de.makerslice.app.printer.BambuModel
import de.makerslice.app.printer.ConnectionKind
import de.makerslice.app.printer.DiscoveredPrinter
import de.makerslice.app.printer.NetworkScanner
import de.makerslice.app.printer.PrinterConnection
import de.makerslice.app.printer.PrinterDriver
import de.makerslice.app.printer.PrinterModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.net.Inet4Address

/** The phone's IPv4 address in the current network and its prefix length (e.g. 192.168.68.23 / 22). */
fun localNetwork(context: Context): Pair<String, Int>? {
    val cm = context.getSystemService(ConnectivityManager::class.java) ?: return null
    // The Wi-Fi (or Ethernet) network itself – with Tailscale on, the "active" network would be the VPN.
    @Suppress("DEPRECATION")
    val network = cm.allNetworks.firstOrNull { n ->
        cm.getNetworkCapabilities(n)?.let { c ->
            (c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) &&
                !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
        } == true
    } ?: cm.activeNetwork
    val props = cm.getLinkProperties(network) ?: return null
    val link = props.linkAddresses.firstOrNull { it.address is Inet4Address && !it.address.isLoopbackAddress } ?: return null
    return link.address.hostAddress!! to link.prefixLength
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PrinterEditScreen(manager: PrinterManager, id: String?, done: (removed: Boolean) -> Unit) {
    val existing = id?.let(manager::printer)
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    // Saveable: turning the phone keeps what was typed.
    var model by rememberSaveable { mutableStateOf(existing?.printerModel ?: PrinterModel.SnapmakerU1) }
    var kind by rememberSaveable { mutableStateOf(existing?.kind ?: ConnectionKind.Moonraker) }
    var name by rememberSaveable { mutableStateOf(existing?.name ?: PrinterModel.SnapmakerU1.displayName) }
    var host by rememberSaveable { mutableStateOf(existing?.host ?: "") }
    var apiKey by rememberSaveable { mutableStateOf(existing?.apiKey ?: "") }
    var serial by rememberSaveable { mutableStateOf(existing?.serial ?: "") }
    var remoteHost by rememberSaveable { mutableStateOf(existing?.remoteHost ?: "") }
    var serialHint by remember { mutableStateOf<String?>(null) }
    var testing by remember { mutableStateOf(false) }
    var testResult by remember { mutableStateOf<String?>(null) }
    var scanning by remember { mutableStateOf(false) }
    var didScan by remember { mutableStateOf(false) }
    var progress by remember { mutableDoubleStateOf(0.0) }
    var found by remember { mutableStateOf<List<DiscoveredPrinter>>(emptyList()) }
    var askRemove by remember { mutableStateOf(false) }
    val account by manager.bambu.account.collectAsStateWithLifecycle()
    // With a Bambu account the address may stay empty: the app then shows the status over the cloud.
    val canSave = host.isNotBlank() || (kind == ConnectionKind.BambuLAN && account != null && serial.isNotBlank())

    fun choose(m: PrinterModel) {
        if (name.isEmpty() || PrinterModel.entries.any { it.displayName == name }) name = m.displayName
        model = m
        kind = m.defaultKind
    }

    fun scan() {
        val net = localNetwork(context)
        if (net == null) { didScan = true; return }
        scanning = true
        progress = 0.0
        scope.launch {
            found = NetworkScanner.scan(net.first, net.second) { p -> scope.launch { progress = p } }
            scanning = false
            didScan = true
        }
    }

    LaunchedEffect(Unit) { if (existing == null) scan() }

    fun connection() = PrinterConnection(
        id = existing?.id ?: java.util.UUID.randomUUID().toString().uppercase(),
        name = name.ifBlank { model.displayName }, host = host.trim(),
        apiKey = apiKey.trim().ifEmpty { null }, model = model.raw, kind = kind,
        serial = serial.trim().ifEmpty { null }, remoteHost = remoteHost.trim().ifEmpty { null },
    )

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(if (existing == null) "Drucker hinzufügen" else "Drucker bearbeiten") },
                navigationIcon = { TextButton(onClick = { done(false) }) { Text("Abbrechen") } },
                actions = {
                    TextButton(onClick = {
                        if (existing == null) manager.add(connection()) else manager.update(connection())
                        done(false)
                    }, enabled = canSave, modifier = Modifier.testTag("savePrinter")) { Text("Sichern") }
                },
            )
        },
    ) { padding ->
        LazyColumn(Modifier.fillMaxSize().padding(padding), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            item {
                Panel("Drucker") {
                    SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                        PrinterModel.entries.forEachIndexed { i, m ->
                            SegmentedButton(selected = model == m, onClick = { choose(m) }, shape = SegmentedButtonDefaults.itemShape(i, PrinterModel.entries.size),
                                modifier = Modifier.testTag("model-${m.raw}"), icon = {}) { Text(m.shortName, maxLines = 1) }
                        }
                    }
                    Spacer(Modifier.height(6.dp))
                    Text(model.displayName, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    if (model == PrinterModel.KobraS1) {
                        Spacer(Modifier.height(8.dp))
                        SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                            SegmentedButton(selected = kind == ConnectionKind.AnycubicLAN, onClick = { kind = ConnectionKind.AnycubicLAN },
                                shape = SegmentedButtonDefaults.itemShape(0, 2)) { Text("LAN-Modus") }
                            SegmentedButton(selected = kind == ConnectionKind.Moonraker, onClick = { kind = ConnectionKind.Moonraker },
                                shape = SegmentedButtonDefaults.itemShape(1, 2)) { Text("Rinkhals") }
                        }
                    }
                    Spacer(Modifier.height(10.dp))
                    OutlinedTextField(name, { name = it }, label = { Text("Name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                }
            }
            item {
                Panel("Im WLAN gefunden") {
                    if (scanning) {
                        Text("Suche im WLAN … ${(progress * 100).toInt()} %", color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.height(6.dp))
                        LinearProgressIndicator(progress = { progress.toFloat() }, modifier = Modifier.fillMaxWidth())
                    }
                    found.forEach { printer ->
                        Row(Modifier.fillMaxWidth().clickable {
                            host = printer.host
                            val m = if (printer.kind == ConnectionKind.BambuLAN) {
                                BambuModel.modelForSerial(serial)?.let { PrinterModel.from(it) } ?: if (model.isBambu) model else PrinterModel.BambuP1S
                            } else printer.suggestedModel
                            choose(m)
                            kind = printer.kind
                            if (printer.kind != ConnectionKind.BambuLAN) name = printer.name
                        }.padding(vertical = 8.dp).testTag("found-${printer.host}"), verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Filled.Print, null, tint = MaterialTheme.colorScheme.primary)
                            Spacer(Modifier.width(12.dp))
                            Column(Modifier.weight(1f)) {
                                Text(printer.name)
                                Text("${printer.host} · ${printer.kind.displayName}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                printer.note?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.tertiary) }
                            }
                            if (host == printer.host) Icon(Icons.Filled.Check, null, tint = MaterialTheme.colorScheme.primary)
                        }
                    }
                    if (!scanning) {
                        if (found.isEmpty() && didScan) {
                            Text("Kein Drucker gefunden. Ist er eingeschaltet, im selben WLAN – und beim Kobra S1 der LAN-Modus an?",
                                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        TextButton(onClick = ::scan, modifier = Modifier.testTag("scan")) {
                            Icon(Icons.Filled.Refresh, null, Modifier.size(18.dp)); Spacer(Modifier.width(6.dp))
                            Text(if (didScan) "Erneut suchen" else "Im WLAN suchen")
                        }
                    }
                }
            }
            item {
                Panel("Adresse") {
                    OutlinedTextField(host, { host = it }, label = { Text("IP-Adresse, z. B. 192.168.1.50") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), modifier = Modifier.fillMaxWidth().testTag("printerHost"))
                    if (kind == ConnectionKind.Moonraker) {
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(apiKey, { apiKey = it }, label = { Text("API-Schlüssel (optional)") }, singleLine = true,
                            visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth())
                    }
                    if (kind == ConnectionKind.BambuLAN) {
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(serial, { new ->
                            serial = new
                            // The serial number names the model: a P1S picked by mistake becomes the A1 (and back).
                            BambuModel.modelForSerial(new)?.let { PrinterModel.from(it) }?.takeIf { it != model }?.let {
                                choose(it)
                                serialHint = "Laut Seriennummer ein ${it.displayName} – Modell umgestellt."
                            }
                        }, label = { Text("Seriennummer (Typenschild)") }, singleLine = true,
                            keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Characters),
                            modifier = Modifier.fillMaxWidth().testTag("printerSerial"))
                        serialHint?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        Spacer(Modifier.height(8.dp))
                        OutlinedTextField(apiKey, { apiKey = it }, label = { Text("Zugangscode (Drucker-Display)") }, singleLine = true,
                            visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth().testTag("printerAccessCode"))
                    }
                    Spacer(Modifier.height(8.dp))
                    Text(footer(model, kind), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    if (kind == ConnectionKind.BambuLAN) {
                        Spacer(Modifier.height(6.dp))
                        Text(if (account != null) "Mit deinem Bambu-Konto darf die IP-Adresse leer bleiben: Dann zeigt die App den Status über die Bambu Cloud (ohne Steuerung)."
                            else "Tipp: Unter Einstellungen → Bambu-Konto lassen sich die Drucker eines Kontos mit Seriennummer und Zugangscode übernehmen.",
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.primary)
                    }
                }
            }
            item {
                Panel("Adresse unterwegs (optional)") {
                    OutlinedTextField(remoteHost, { remoteHost = it }, label = { Text("z. B. snapmaker-u1 oder 100.101.102.103") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), modifier = Modifier.fillMaxWidth())
                    Spacer(Modifier.height(6.dp))
                    Text("Nur nötig, wenn der Drucker über Tailscale eine eigene Adresse hat. Gibt eine Brücke zu Hause dein ganzes Heimnetz frei, bleibt das Feld leer – die App erreicht den Drucker unterwegs unter seiner gewohnten Adresse (Tailscale-App einschalten).",
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            item {
                Panel("Verbindung") {
                    OutlinedButton(onClick = {
                        testing = true
                        testResult = null
                        scope.launch {
                            val c = connection()
                            val targets = listOf(c to if (c.remote == null) "" else "Zuhause: ") + (c.remote?.let { listOf(it to "Unterwegs: ") } ?: emptyList())
                            val lines = targets.map { (target, label) ->
                                val d = PrinterDriver.make(target)
                                val line = try {
                                    val s = withContext(Dispatchers.IO) { withTimeoutOrNull(20_000) { d.status() } } ?: throw Exception("Zeitüberschreitung")
                                    "✅ ${label}Verbunden – Status: ${s.state.displayName}" + (s.firmware?.let { ", Firmware $it" } ?: "")
                                } catch (e: Exception) {
                                    "❌ $label${e.message}"
                                }
                                d.disconnect()
                                line
                            }
                            testResult = lines.joinToString("\n")
                            testing = false
                        }
                    }, enabled = host.isNotBlank() && !testing, modifier = Modifier.testTag("testConnection")) {
                        if (testing) { CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp); Spacer(Modifier.width(8.dp)) }
                        Text("Verbindung testen")
                    }
                    testResult?.let { Spacer(Modifier.height(8.dp)); Text(it, modifier = Modifier.testTag("testResult")) }
                }
            }
            if (existing != null) item {
                HorizontalDivider()
                Spacer(Modifier.height(6.dp))
                Button(onClick = { askRemove = true }, colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                    modifier = Modifier.fillMaxWidth()) { Text("Drucker entfernen") }
            }
        }
    }

    if (askRemove && existing != null) {
        AlertDialog(onDismissRequest = { askRemove = false }, title = { Text("„${existing.name}“ entfernen?") },
            text = { Text("Der Drucker verschwindet nur aus der App; am Drucker selbst ändert sich nichts.") },
            confirmButton = { TextButton(onClick = { askRemove = false; manager.remove(existing); done(true) }) { Text("Entfernen") } },
            dismissButton = { TextButton(onClick = { askRemove = false }) { Text("Zurück") } })
    }
}

private fun footer(model: PrinterModel, kind: ConnectionKind) = when {
    model == PrinterModel.KobraS1 && kind == ConnectionKind.AnycubicLAN ->
        "Am Kobra S1 unter Einstellungen → Netzwerk den LAN-Modus einschalten. Die IP steht im selben Menü. Im LAN-Modus ist die Anycubic-Cloud-App getrennt."
    model == PrinterModel.KobraS1 -> "Für Kobra S1 mit der Community-Firmware Rinkhals (Moonraker auf Port 7125)."
    model == PrinterModel.BambuP1S ->
        "Am P1S unter Einstellungen → WLAN den LAN-Modus einschalten. Dort stehen IP-Adresse und Zugangscode; die Seriennummer steht auf dem Typenschild. Für den Druck muss eine microSD-Karte im Drucker stecken."
    model == PrinterModel.BambuA1 ->
        "Am A1 unter Einstellungen → WLAN den LAN-Modus („LAN Only“) einschalten. Dort stehen IP-Adresse und Zugangscode; die Seriennummer (beginnt mit 039) steht auf dem Aufkleber am Drucker. Für den Druck muss eine microSD-Karte im Drucker stecken."
    else -> "Die IP findest du am U1 unter Einstellungen → WLAN. Port 7125 wird automatisch verwendet."
}
