package de.makerslice.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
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
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Print
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import de.makerslice.app.model.PrinterManager
import de.makerslice.app.printer.PrinterConnection
import de.makerslice.app.printer.PrinterStatus

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PrintersScreen(manager: PrinterManager, open: (String) -> Unit, add: () -> Unit) {
    val printers by manager.printers.collectAsStateWithLifecycle()
    val statuses by manager.statuses.collectAsStateWithLifecycle()
    val errors by manager.errors.collectAsStateWithLifecycle()
    val routes by manager.routes.collectAsStateWithLifecycle()

    Scaffold(
        topBar = { TopAppBar(title = { Text("Drucker") }) },
        floatingActionButton = {
            if (printers.isNotEmpty()) {
                ExtendedFloatingActionButton(onClick = add, icon = { Icon(Icons.Filled.Add, null) }, text = { Text("Drucker hinzufügen") },
                    modifier = Modifier.testTag("addPrinter"))
            }
        },
    ) { padding ->
        if (printers.isEmpty()) {
            Column(Modifier.fillMaxSize().padding(padding).padding(32.dp), horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center) {
                Icon(Icons.Filled.Print, null, Modifier.size(56.dp), tint = MaterialTheme.colorScheme.primary)
                Spacer(Modifier.height(16.dp))
                Text("Kein Drucker", style = MaterialTheme.typography.headlineSmall)
                Spacer(Modifier.height(8.dp))
                Text("Füge deinen Snapmaker U1, Anycubic Kobra S1, Bambu Lab P1S oder A1 hinzu. Der Drucker muss im selben WLAN sein.",
                    textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Spacer(Modifier.height(20.dp))
                Button(onClick = add, modifier = Modifier.testTag("addPrinter")) { Text("Drucker hinzufügen") }
            }
        } else {
            LazyColumn(Modifier.fillMaxSize().padding(padding), contentPadding = PaddingValues(16.dp, 8.dp, 16.dp, 96.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp)) {
                items(printers, key = { it.id }) { p ->
                    PrinterRow(p, statuses[p.id], errors[p.id], routes[p.id]?.label) { open(p.id) }
                }
            }
        }
    }
}

@Composable
private fun PrinterRow(p: PrinterConnection, status: PrinterStatus?, error: String?, routeLabel: String?, onClick: () -> Unit) {
    val online = status != null && error == null
    Card(Modifier.fillMaxWidth().clickable(onClick = onClick).testTag("printer-${p.name}")) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(10.dp).background(if (online) status!!.state.color else MaterialTheme.colorScheme.outline, CircleShape))
                Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) {
                    Text(p.name, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(p.printerModel.displayName + (routeLabel?.let { " · $it" } ?: ""), style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Text(
                    when {
                        status == null && error == null -> "Verbinde …"
                        !online -> "Nicht erreichbar"
                        else -> status!!.state.displayName
                    },
                    style = MaterialTheme.typography.labelLarge,
                    color = if (online) status!!.state.color else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (online && status!!.isActive) {
                Spacer(Modifier.height(12.dp))
                Text(status.fileName ?: "", maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
                Spacer(Modifier.height(6.dp))
                LinearProgressIndicator(progress = { status.progress.toFloat().coerceIn(0f, 1f) }, modifier = Modifier.fillMaxWidth(),
                    color = status.state.color)
                Spacer(Modifier.height(4.dp))
                Text(
                    "${(status.progress * 100).toInt()} %" + (status.remainingSeconds?.let { " · noch ${Format.duration(it)}" } ?: ""),
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            } else if (online) {
                Spacer(Modifier.height(8.dp))
                val nozzle = status!!.tools.firstOrNull()
                Text(
                    listOfNotNull(nozzle?.let { "Düse ${Format.temperature(it.temperature, it.target)}" }, "Bett ${Format.temperature(status.bed.temperature, status.bed.target)}")
                        .joinToString("  ·  "),
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}
