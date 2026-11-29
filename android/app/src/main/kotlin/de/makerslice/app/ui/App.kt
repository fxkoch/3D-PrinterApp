package de.makerslice.app.ui

import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Print
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import de.makerslice.app.model.PrinterManager

/** Bottom tabs and the screens behind them. */
@Composable
fun MakerSliceRoot(manager: PrinterManager, openPrinter: String? = null, opened: () -> Unit = {}) {
    val nav = rememberNavController()
    LaunchedEffect(openPrinter) {
        val id = openPrinter ?: return@LaunchedEffect
        if (manager.printer(id) != null) nav.navigate("printer/$id") { launchSingleTop = true }
        opened()
    }
    val snackbar = remember { SnackbarHostState() }
    val failure by manager.failure.collectAsStateWithLifecycle()
    LaunchedEffect(failure) {
        failure?.let {
            // Long explanations need time to read; the user closes them.
            snackbar.showSnackbar(it, withDismissAction = true, duration = SnackbarDuration.Long)
            manager.clearFailure()
        }
    }
    val entry by nav.currentBackStackEntryAsState()
    val route = entry?.destination?.route ?: "printers"
    val tabs = listOf(Triple("printers", "Drucker", Icons.Filled.Print), Triple("settings", "Einstellungen", Icons.Filled.Settings))

    // The screens draw their own top bars (with the status bar inset); here only the tab bar is added.
    Scaffold(
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        snackbarHost = { SnackbarHost(snackbar) },
        bottomBar = {
            if (route in tabs.map { it.first }) {
                NavigationBar {
                    tabs.forEach { (target, label, icon) ->
                        NavigationBarItem(
                            selected = route == target,
                            onClick = {
                                nav.navigate(target) {
                                    popUpTo(nav.graph.findStartDestination().id) { saveState = true }
                                    launchSingleTop = true
                                    restoreState = true
                                }
                            },
                            icon = { Icon(icon, contentDescription = null) },
                            label = { Text(label) },
                            modifier = Modifier.testTag("tab-$target"),
                        )
                    }
                }
            }
        },
    ) { padding ->
        NavHost(nav, startDestination = "printers", modifier = Modifier.padding(padding).consumeWindowInsets(padding)) {
            composable("printers") {
                PrintersScreen(manager, open = { nav.navigate("printer/$it") }, add = { nav.navigate("edit/new") })
            }
            composable("printer/{id}") { back ->
                val id = back.arguments?.getString("id") ?: return@composable
                PrinterDetailScreen(manager, id, back = { nav.popBackStack() }, edit = { nav.navigate("edit/$id") },
                    openLog = { nav.navigate("log") })
            }
            composable("edit/{id}") { back ->
                val id = back.arguments?.getString("id")?.takeIf { it != "new" }
                PrinterEditScreen(manager, id, done = { removed ->
                    if (removed) nav.popBackStack("printers", inclusive = false) else nav.popBackStack()
                })
            }
            composable("settings") { SettingsScreen(manager, openLog = { nav.navigate("log") }, openBambu = { nav.navigate("bambu") }) }
            composable("bambu") { BambuAccountScreen(manager, back = { nav.popBackStack() }, openPrinters = {
                nav.navigate("printers") { popUpTo(nav.graph.findStartDestination().id); launchSingleTop = true }
            }) }
            composable("log") { LogScreen(manager, back = { nav.popBackStack() }) }
        }
    }
}
