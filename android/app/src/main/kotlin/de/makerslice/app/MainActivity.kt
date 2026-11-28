package de.makerslice.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import de.makerslice.app.ui.MakerSliceRoot
import de.makerslice.app.ui.MakerSliceTheme

class MainActivity : ComponentActivity() {
    private val manager get() = (application as MakerSliceApplication).printers

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { MakerSliceTheme { MakerSliceRoot(manager) } }
    }

    /** Printers are only asked while the app is in front (like on the iPhone). */
    override fun onStart() {
        super.onStart()
        manager.startPolling()
    }

    override fun onStop() {
        super.onStop()
        manager.stopPolling()
        manager.disconnectAll()
    }
}
