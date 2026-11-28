package de.makerslice.app.ui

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
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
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
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import de.makerslice.app.model.PrinterManager
import de.makerslice.app.printer.BambuCloud
import de.makerslice.app.printer.ConnectionKind
import de.makerslice.app.printer.PrinterConnection
import kotlinx.coroutines.launch

private sealed class Step {
    data object Credentials : Step()
    data object EmailCode : Step()
    data class Tfa(val key: String) : Step()
}

/** Bambu Lab account: login (password, e-mail code or two-factor code), the printers of the account, logout. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BambuAccountScreen(manager: PrinterManager, back: () -> Unit, openPrinters: () -> Unit) {
    val account by manager.bambu.account.collectAsStateWithLifecycle()
    val printers by manager.printers.collectAsStateWithLifecycle()
    val scope = rememberCoroutineScope()
    var email by remember { mutableStateOf(account?.email ?: "") }
    var password by remember { mutableStateOf("") }
    var code by remember { mutableStateOf("") }
    var region by remember { mutableStateOf(account?.region ?: BambuCloud.Region.Global) }
    var step by remember { mutableStateOf<Step>(Step.Credentials) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var devices by remember { mutableStateOf<List<BambuCloud.Device>?>(null) }

    fun attempt(block: suspend () -> Unit) {
        busy = true
        message = null
        scope.launch {
            try { block() } catch (e: Exception) { message = e.message ?: e.javaClass.simpleName }
            busy = false
        }
    }

    suspend fun finish(result: BambuCloud.LoginStep) {
        when (result) {
            is BambuCloud.LoginStep.Done -> {
                manager.bambu.save(BambuCloud.account(email, region, result))
                manager.accountChanged()
                password = ""; code = ""; step = Step.Credentials
            }
            BambuCloud.LoginStep.NeedsEmailCode -> {
                BambuCloud.sendEmailCode(email, region)
                step = Step.EmailCode
                message = "Bambu Lab hat dir einen Code per E-Mail geschickt."
            }
            is BambuCloud.LoginStep.NeedsTfa -> step = Step.Tfa(result.tfaKey)
        }
    }

    val current = account
    LaunchedEffect(current) {
        devices = null
        if (current != null && !current.expired) {
            devices = runCatching { BambuCloud.devices(current) }.onFailure { message = it.message }.getOrNull()
        }
    }

    Scaffold(topBar = {
        TopAppBar(title = { Text("Bambu-Konto") }, navigationIcon = { IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Zurück") } })
    }) { padding ->
        LazyColumn(Modifier.fillMaxSize().padding(padding), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (current == null || current.expired) {
                item {
                    Panel(if (current?.expired == true) "Anmeldung abgelaufen" else "Anmelden") {
                        when (val st = step) {
                            Step.Credentials -> {
                                OutlinedTextField(email, { email = it }, label = { Text("E-Mail") }, singleLine = true,
                                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email), modifier = Modifier.fillMaxWidth().testTag("bambuEmail"))
                                Spacer(Modifier.height(8.dp))
                                OutlinedTextField(password, { password = it }, label = { Text("Passwort") }, singleLine = true,
                                    visualTransformation = PasswordVisualTransformation(),
                                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth().testTag("bambuPassword"))
                                Spacer(Modifier.height(8.dp))
                                SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                                    BambuCloud.Region.entries.forEachIndexed { i, r ->
                                        SegmentedButton(selected = region == r, onClick = { region = r }, shape = SegmentedButtonDefaults.itemShape(i, 2), icon = {}) {
                                            Text(if (r == BambuCloud.Region.Global) "Weltweit" else "China")
                                        }
                                    }
                                }
                                Spacer(Modifier.height(10.dp))
                                Button(onClick = { attempt { finish(BambuCloud.login(email, password, region)) } },
                                    enabled = !busy && email.contains("@") && password.isNotEmpty(), modifier = Modifier.fillMaxWidth().testTag("bambuLogin")) { Text("Anmelden") }
                                TextButton(onClick = { attempt { BambuCloud.sendEmailCode(email, region); step = Step.EmailCode; message = "Bambu Lab hat dir einen Code per E-Mail geschickt." } },
                                    enabled = !busy && email.contains("@"), modifier = Modifier.testTag("bambuCodeLogin")) {
                                    Text("Ohne Passwort: Code per E-Mail (Google-/Apple-Konto)")
                                }
                            }
                            Step.EmailCode, is Step.Tfa -> {
                                Text(if (st is Step.Tfa) "Code aus deiner Authentifizierungs-App" else "Code aus der E-Mail von Bambu Lab an $email")
                                Spacer(Modifier.height(8.dp))
                                OutlinedTextField(code, { code = it.filter(Char::isDigit).take(8) }, label = { Text("Code") }, singleLine = true,
                                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.fillMaxWidth().testTag("bambuCode"))
                                Spacer(Modifier.height(10.dp))
                                Button(onClick = {
                                    attempt {
                                        finish(if (st is Step.Tfa) BambuCloud.loginWithTfa(st.key, code, region) else BambuCloud.loginWithEmailCode(email, code, region))
                                    }
                                }, enabled = !busy && code.length >= 4, modifier = Modifier.fillMaxWidth().testTag("bambuCodeConfirm")) { Text("Bestätigen") }
                                TextButton(onClick = { step = Step.Credentials; code = ""; message = null }) { Text("Zurück") }
                            }
                        }
                        if (busy) { Spacer(Modifier.height(8.dp)); CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp) }
                        message?.let { Spacer(Modifier.height(8.dp)); Text(it, style = MaterialTheme.typography.bodySmall, modifier = Modifier.testTag("bambuMessage")) }
                    }
                }
                item { WhatTheAccountDoes() }
            } else {
                item {
                    Panel("Angemeldet") {
                        Text(current.email, style = MaterialTheme.typography.titleMedium)
                        Text(current.region.label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.height(8.dp))
                        OutlinedButton(onClick = { manager.bambu.logout(); manager.accountChanged() }, modifier = Modifier.testTag("bambuLogout")) { Text("Abmelden") }
                    }
                }
                item {
                    Panel("Drucker im Konto") {
                        val list = devices
                        if (list == null && message == null) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                        if (list != null && list.isEmpty()) Text("Im Konto ist kein Drucker.", color = MaterialTheme.colorScheme.onSurfaceVariant)
                        list?.forEachIndexed { i, d ->
                            if (i > 0) HorizontalDivider(Modifier.padding(vertical = 6.dp))
                            val known = printers.firstOrNull { it.serial.equals(d.serial, ignoreCase = true) }
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f)) {
                                    Text(d.name)
                                    Text(listOf(d.productName.ifEmpty { d.modelId }, if (d.online) "online" else "offline", d.printStatus?.let(::cloudState))
                                        .filterNotNull().joinToString(" · "), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                                val model = d.model
                                when {
                                    known != null -> Text("in der App", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.primary)
                                    model == null -> Text("noch nicht unterstützt", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                    else -> TextButton(onClick = {
                                        manager.add(PrinterConnection(name = d.name, host = "", apiKey = d.accessCode, model = model.raw,
                                            kind = ConnectionKind.BambuLAN, serial = d.serial))
                                    }, modifier = Modifier.testTag("addCloud-${d.serial}")) { Text("Hinzufügen") }
                                }
                            }
                        }
                        message?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error) }
                        if (list?.any { d -> printers.any { it.serial.equals(d.serial, ignoreCase = true) } } == true) {
                            Spacer(Modifier.height(8.dp))
                            OutlinedButton(onClick = openPrinters) { Text("Zu den Druckern") }
                        }
                    }
                }
                item { WhatTheAccountDoes() }
            }
        }
    }
}

private fun cloudState(s: String) = when (s.uppercase()) {
    "RUNNING", "PREPARE" -> "druckt"
    "PAUSE" -> "pausiert"
    "FINISH" -> "fertig"
    "FAILED" -> "Fehler"
    "IDLE" -> "bereit"
    else -> null
}

@Composable
private fun WhatTheAccountDoes() {
    Panel("Was das Konto bringt") {
        Text(
            "• Die Drucker deines Kontos lassen sich mit einem Tipp übernehmen – Seriennummer und Zugangscode kommen aus dem Konto.\n" +
                "• Ist der Drucker nicht im selben WLAN, zeigt die App seinen Status über die Bambu Cloud: Fortschritt, Restzeit, Temperaturen, AMS.\n" +
                "• Steuern und Drucke starten erlaubt Bambu anderen Apps über die Cloud nicht mehr (Firmware mit „Authorization Control“). " +
                "Das geht im Heimnetz mit LAN-Modus und Entwicklermodus – oder mit Bambu Handy.\n" +
                "• MakerSlice speichert nur das Anmelde-Token verschlüsselt auf diesem Handy, nicht dein Passwort. Es gilt etwa drei Monate.",
            style = MaterialTheme.typography.bodySmall,
        )
    }
}
