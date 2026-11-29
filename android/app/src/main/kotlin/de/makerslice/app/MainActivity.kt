package de.makerslice.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.mutableStateOf
import androidx.core.content.ContextCompat
import de.makerslice.app.ui.MakerSliceRoot
import de.makerslice.app.ui.MakerSliceTheme

class MainActivity : ComponentActivity() {
    private val manager get() = (application as MakerSliceApplication).printers
    /** Printer to open (tapped notification). */
    private val openPrinter = mutableStateOf<String?>(null)
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (savedInstanceState == null) openPrinter.value = intent?.getStringExtra(EXTRA_PRINTER)
        setContent { MakerSliceTheme { MakerSliceRoot(manager, openPrinter.value) { openPrinter.value = null } } }
        // Android 13+: notifications ("Druck fertig") need the user's permission – asked once, when there is a printer
        // (not again after turning the phone or after a "no").
        val prefs = getSharedPreferences("makerslice", MODE_PRIVATE)
        if (savedInstanceState == null && Build.VERSION.SDK_INT >= 33 && manager.printers.value.isNotEmpty() &&
            !prefs.getBoolean("askedNotifications", false) &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            prefs.edit().putBoolean("askedNotifications", true).apply()
            askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra(EXTRA_PRINTER)?.let { openPrinter.value = it }
    }

    /** Printers are polled while the app is in front; in the background a check runs every 15 minutes. */
    override fun onStart() {
        super.onStart()
        manager.inForeground = true
        manager.startPolling()
    }

    override fun onStop() {
        super.onStop()
        // Turning the phone or switching dark mode recreates the screen – the connections stay.
        if (isChangingConfigurations) return
        manager.inForeground = false
        manager.stopPolling()
        manager.disconnectAll()
    }

    companion object {
        const val EXTRA_PRINTER = "printer"
    }
}
