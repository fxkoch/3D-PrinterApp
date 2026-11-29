package de.makerslice.app.ui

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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import de.makerslice.app.model.PrinterManager
import de.makerslice.app.printer.PrinterEvent

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(manager: PrinterManager, openLog: () -> Unit, openBambu: () -> Unit) {
    val context = LocalContext.current
    val account by manager.bambu.account.collectAsStateWithLifecycle()
    val version = runCatching { context.packageManager.getPackageInfo(context.packageName, 0).versionName }.getOrNull() ?: ""
    Scaffold(topBar = { TopAppBar(title = { Text("Einstellungen") }) }) { padding ->
        LazyColumn(Modifier.fillMaxSize().padding(padding), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item {
                Panel("Protokoll") {
                    Row(Modifier.fillMaxWidth().clickable(onClick = openLog).padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("Meldungen der Drucker und der App", Modifier.weight(1f))
                        Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, null)
                    }
                }
            }
            item {
                Panel("Bambu-Konto") {
                    Row(Modifier.fillMaxWidth().clickable(onClick = openBambu).padding(vertical = 4.dp).testTag("bambuAccount"), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(account?.let { "Angemeldet: ${it.email}" } ?: "Anmelden")
                            Text(if (account == null) "Bambu-Drucker aus dem Konto übernehmen und ihren Status von überall sehen."
                                else if (account!!.expired) "Anmeldung abgelaufen – bitte neu anmelden." else "Drucker des Kontos, Abmelden",
                                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, null)
                    }
                }
            }
            item {
                Panel("Bambu aus der Ferne") {
                    Text(
                        "Was Bambu anderen Apps erlaubt (Firmware mit „Authorization Control“):\n" +
                            "• Normalbetrieb mit Bambu Handy: MakerSlice zeigt den Status über das Bambu-Konto – von überall – und schaltet das Licht. Drucken und Steuern: Bambu Handy.\n" +
                            "• Volle Steuerung: am Drucker Einstellungen → WLAN → LAN-Modus und „Entwicklermodus“ einschalten. Dann druckt und steuert MakerSlice im Heimnetz; Bambu Handy und die Cloud gehen dann nicht mehr.\n" +
                            "• Unterwegs mit voller Steuerung: zusätzlich zu Hause ein Gerät mit Tailscale, das das Heimnetz freigibt (z. B. ein PC oder Raspberry Pi als „Subnet Router“), und Tailscale auf dem Handy. Die Drucker behalten ihre Adressen.\n" +
                            "• Kamera: P1S und A1 zeigt MakerSlice im Heimnetz und über Tailscale – über die Cloud nicht.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
            item {
                Panel("Fernzugriff (unterwegs)") {
                    Text("Unterwegs erreicht die App deine Drucker über Tailscale: Tailscale-App aus dem Play Store installieren, mit demselben Konto anmelden wie zu Hause und einschalten. Gibt eine Brücke zu Hause (z. B. Tailscale auf dem U1) das Heimnetz frei, ändert sich in MakerSlice nichts – die Drucker behalten ihre Adressen.",
                        style = MaterialTheme.typography.bodyMedium)
                }
            }
            item {
                Panel("Diese Version") {
                    Text("MakerSlice für Android $version", style = MaterialTheme.typography.bodyMedium)
                    Spacer(Modifier.height(6.dp))
                    Text("Drucker anzeigen und steuern, Kamera (U1, Kobra S1, Bambu), fertige Druckdateien senden, Benachrichtigungen, Bambu-Konto mit Status über die Cloud. Bibliothek und Slicen folgen.",
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LogScreen(manager: PrinterManager, back: () -> Unit) {
    val events by manager.events.collectAsStateWithLifecycle()
    Scaffold(topBar = {
        TopAppBar(title = { Text("Protokoll") }, navigationIcon = { IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Zurück") } })
    }) { padding ->
        if (events.isEmpty()) {
            Column(Modifier.fillMaxSize().padding(padding).padding(32.dp), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
                Text("Noch keine Meldungen.", color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        } else {
            LazyColumn(Modifier.fillMaxSize().padding(padding), contentPadding = PaddingValues(16.dp)) {
                items(events) { e ->
                    Column(Modifier.padding(vertical = 8.dp)) {
                        Text("${Format.time(e.time)} · ${e.source}", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Text(e.message, color = when (e.level) {
                            PrinterEvent.Level.Error -> MaterialTheme.colorScheme.error
                            PrinterEvent.Level.Warning -> Color(0xFFB7791F)
                            PrinterEvent.Level.Info -> MaterialTheme.colorScheme.onSurface
                        })
                    }
                    HorizontalDivider()
                }
            }
        }
    }
}
