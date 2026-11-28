package de.makerslice.app

import android.app.Application
import de.makerslice.app.model.Notifier
import de.makerslice.app.model.PrinterManager

class MakerSliceApplication : Application() {
    val printers: PrinterManager get() = PrinterManager.get(this)

    override fun onCreate() {
        super.onCreate()
        Notifier.setup(this)
    }
}
